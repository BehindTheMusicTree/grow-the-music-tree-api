#!/usr/bin/env python3
"""Drain running imports, then migrate, while holding the host's deploy pipeline lock.

The host's pipelines (nightly and requested runs) take the same flock on the lock file, so none starts between the
drain and the end of migrate. The lock is bind-mounted by run-coolify-oneshot (`pipeline_lock: 'true'`) and must be
held from the first phase to the last: the file descriptor stays open in this process and is inherited by each
manage.py child (pass_fds), so the lock lives as long as any of them does.

Exit 75 means the lock was busy and nothing ran. Any child failure, 75 included, is a plain error.
Stdlib only: it runs in the image before the migrations.
"""

import argparse
import fcntl
import os
import re
import signal
import stat
import subprocess
import sys
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path

DEFAULT_LOCK = Path("/run/deploy-pipeline.lock")
MANAGE_PY = Path(__file__).resolve().parent.parent / "manage.py"
CONTENTION = 75
DRAIN_ARGS = ("wait_for_import_drain", "--timeout", "2700")
MIGRATE_ARGS = ("migrate", "--no-input")
PHASE_TIMEOUTS = (3000.0, 3600.0)  # drain: 50 min, migrate: 60 min; the workflow step bounds the whole thing.
STOP_GRACE = 30.0
# A failed phase's Postgres backends outlive its client unless terminated; see terminate_backends.
APP_PREFIX = "grow-deploy-migrate-"
CLEANUP_APPNAME = "grow-deploy-cleanup"
CLEANUP_TIMEOUT = 60.0
CLEANUP_BACKEND_TIMEOUT = 45
MOUNT_TABLE = Path("/proc/self/mountinfo")


class LockBusy(Exception):
    pass


class LockError(Exception):
    pass


def unescape_mount_path(value: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), value)


def check_mount_point(lock_path: Path) -> None:
    try:
        table = MOUNT_TABLE.read_text().splitlines()
    except OSError as error:
        raise LockError(f"cannot read {MOUNT_TABLE} to check that {lock_path} is mounted: {error}") from error
    mount_points = {unescape_mount_path(line.split(" ")[4]) for line in table if len(line.split(" ")) > 4}
    if str(lock_path) not in mount_points:
        raise LockError(f"{lock_path} is not a mount point: the pipeline lock must be bind-mounted by the host")


def acquire(lock_path: Path, *, require_mount: bool) -> int:
    """Open the lock file without creating it and take an exclusive flock. Returns the descriptor to keep open."""
    try:
        fd = os.open(lock_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as error:
        raise LockError(f"cannot open pipeline lock {lock_path}: {error}") from error
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise LockError(f"pipeline lock {lock_path} is not a regular file")
        if require_mount:
            check_mount_point(lock_path)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise LockBusy from None
    except LockError, OSError:
        os.close(fd)
        raise
    return fd


def run_phase(
    manage_py: Path, args: Sequence[str], fd: int, timeout: float, state: dict, env: Mapping[str, str]
) -> int:
    child = subprocess.Popen(
        [sys.executable, str(manage_py), *args], pass_fds=(fd,), cwd=manage_py.parent, env=dict(env)
    )
    state["child"] = child
    try:
        return child.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"ERROR: manage.py {args[0]} timed out after {timeout:.0f}s; stopping it.", file=sys.stderr)
        child.terminate()
        try:
            child.wait(timeout=STOP_GRACE)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        return 1
    finally:
        state["child"] = None


def cleanup(manage_py: Path, name: str, fd: int, timeout: float, state: dict) -> None:
    # Best effort: a backend that survives this is reported, and the run still fails with the phase's own status.
    args = ("terminate_backends", "--application-name", name, "--timeout", str(CLEANUP_BACKEND_TIMEOUT))
    if run_phase(manage_py, args, fd, timeout, state, {**os.environ, "PGAPPNAME": CLEANUP_APPNAME}) != 0:
        print(
            f"ERROR: backends of {name} may still run; check pg_stat_activity before the next deploy.", file=sys.stderr
        )


def main(
    argv: Sequence[str] | None = None,
    *,
    lock_path: Path = DEFAULT_LOCK,
    manage_py: Path = MANAGE_PY,
    require_mount: bool = True,
    timeouts: tuple[float, float] = PHASE_TIMEOUTS,
    cleanup_timeout: float = CLEANUP_TIMEOUT,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--skip-import-drain", action="store_true", help="Skip the drain only (urgent hotfix); the lock is still taken."
    )
    options = parser.parse_args(argv)

    # The CLI relays SSH hang-ups as SIGHUP to this process; children inherit SIG_IGN, so migrate survives them.
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    state: dict = {"child": None, "signal": None}

    def relay(signum: int, _frame: object) -> None:
        state["signal"] = signum
        if state["child"] is not None:
            state["child"].send_signal(signum)

    signal.signal(signal.SIGTERM, relay)
    signal.signal(signal.SIGINT, relay)

    try:
        fd = acquire(lock_path, require_mount=require_mount)
    except LockBusy:
        print("Deploy pipeline lock busy: nothing run.", file=sys.stderr)
        return CONTENTION
    except LockError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1

    name = APP_PREFIX + uuid.uuid4().hex[:12]
    phase_env = {**os.environ, "PGAPPNAME": name}
    try:
        phases = [] if options.skip_import_drain else [(DRAIN_ARGS, timeouts[0])]
        phases.append((MIGRATE_ARGS, timeouts[1]))
        code = 0
        for args, timeout in phases:
            if state["signal"]:
                code = 128 + state["signal"]
                break
            status = run_phase(manage_py, args, fd, timeout, state, phase_env)
            if status != 0:
                if state["signal"]:
                    code = 128 + state["signal"]
                else:
                    print(f"ERROR: manage.py {args[0]} failed with status {status}.", file=sys.stderr)
                    code = 1
                break
        if code:
            # Still under the lock: the next deploy must not start while this phase's backends run.
            cleanup(manage_py, name, fd, cleanup_timeout, state)
        return code
    finally:
        os.close(fd)


if __name__ == "__main__":
    sys.exit(main())
