#!/usr/bin/env python3
"""Drain running imports, then migrate, while holding the host's deploy pipeline lock.

The host's pipelines (nightly and requested runs) take the same flock on the lock file, so none starts between the
drain and the end of migrate. The lock is bind-mounted by run-coolify-oneshot (`pipeline_lock: 'true'`) and must be
held from the first phase to the last: the file descriptor stays open in this process and is inherited by each
manage.py child (pass_fds), so the lock lives as long as any of them does.

flock is released when its last descriptor closes, which can be before PostgreSQL ends a killed client's last
statement. The migration state file (bind-mounted read-write by run-coolify-oneshot with `migration_state: 'true'`)
fences admission instead: it holds `active <token>` from before each child, and returns to `idle` after a clean exit
or once terminate_backends confirms that no backend of the token is left. Pipelines check it under the same lock;
anything but `idle` needs an operator.

A busy lock is polled for up to LOCK_WAIT seconds: the host's other holders leave only short gaps between runs.
The time waited comes out of the drain's budget, so wait, drain and migrate still end before the workflow step timeout.
Exit 75 means the lock stayed busy for the whole wait and nothing ran. Any child failure, 75 included, is a plain
error.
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
import time
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path

DEFAULT_LOCK = Path("/run/deploy-pipeline.lock")
DEFAULT_STATE = Path("/run/deploy-migration.state")
MANAGE_PY = Path(__file__).resolve().parent.parent / "manage.py"
CONTENTION = 75
# The job must stay within the organisation's 120-minute cap; a longer hold defers the deploy, which then retries.
LOCK_WAIT = 1800.0
LOCK_POLL = 2.0
DRAIN_TIMEOUT = 2700
MIGRATE_ARGS = ("migrate", "--no-input")
PHASE_TIMEOUTS = (2880.0, 3300.0)  # drain: 48 min less the lock wait, migrate: 55 min.
STOP_GRACE = 30.0
# A failed phase's Postgres backends outlive its client unless terminated; see terminate_backends.
APP_PREFIX = "grow-deploy-migrate-"
CLEANUP_APPNAME = "grow-deploy-cleanup"
CLEANUP_TIMEOUT = 60.0
CLEANUP_BACKEND_TIMEOUT = 45
MOUNT_TABLE = Path("/proc/self/mountinfo")
IDLE = b"idle\n"
STATE_READ_LIMIT = 128
NOT_IDLE = "Migration state not confirmed idle; operator recovery required"


class LockBusy(Exception):
    pass


class LockError(Exception):
    pass


class StateError(Exception):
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


def wait_for_lock(lock_path: Path, *, require_mount: bool, lock_wait: float, state: dict) -> int | None:
    """Poll until the lock is taken; None when a signal ended the wait, LockBusy when `lock_wait` is spent."""
    started = time.monotonic()
    waiting = False
    while not state["signal"]:
        try:
            # Each busy attempt closes its descriptor: the host names whoever has the file open as a lock holder.
            fd = acquire(lock_path, require_mount=require_mount)
        except LockBusy:
            remaining = started + lock_wait - time.monotonic()
            if remaining <= 0:
                raise
            if not waiting:
                print(f"Deploy pipeline lock busy: waiting up to {lock_wait:.0f}s.", file=sys.stderr, flush=True)
                waiting = True
            time.sleep(min(LOCK_POLL, remaining))
            continue
        if waiting:
            print(f"Deploy pipeline lock obtained after {time.monotonic() - started:.0f}s.", file=sys.stderr)
        return fd
    return None


def read_state(fd: int) -> bytes:
    try:
        return os.pread(fd, STATE_READ_LIMIT, 0)
    except OSError as error:
        raise StateError(f"cannot read migration state: {error}") from error


def open_state(state_path: Path, *, require_mount: bool) -> int:
    """Open the state file read-write without creating it; it must be a regular file holding exactly idle."""
    try:
        fd = os.open(state_path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as error:
        raise StateError(f"cannot open migration state {state_path}: {error}") from error
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise StateError(f"migration state {state_path} must be a regular file with a single link")
        if require_mount:
            try:
                check_mount_point(state_path)
            except LockError as error:
                raise StateError(str(error)) from error
        if read_state(fd) != IDLE:
            raise StateError(f"migration state {state_path} is not idle; nothing run. {NOT_IDLE}")
    except BaseException:
        os.close(fd)
        raise
    return fd


def publish_state(fd: int, value: bytes) -> None:
    """Replace the state in place and make it durable. Only an exact readback counts as written."""
    try:
        written = 0
        while written < len(value):
            count = os.pwrite(fd, value[written:], written)
            if count <= 0:
                raise StateError("migration state write made no progress")
            written += count
        os.ftruncate(fd, len(value))
        os.fsync(fd)
    except OSError as error:
        raise StateError(f"cannot write migration state: {error}") from error
    if read_state(fd) != value:
        raise StateError("migration state readback does not match what was written")


def restore_idle(fd: int, active: bytes) -> None:
    # Only this run's own token may be cleared: anything else means someone else changed the fence.
    if read_state(fd) != active:
        raise StateError("migration state does not hold this run's token; not clearing it")
    publish_state(fd, IDLE)


def run_phase(
    manage_py: Path,
    args: Sequence[str],
    fd: int,
    timeout: float,
    state: dict,
    env: Mapping[str, str],
    *,
    forward_signals: bool = True,
) -> int:
    try:
        child = subprocess.Popen(
            [sys.executable, str(manage_py), *args], pass_fds=(fd,), cwd=manage_py.parent, env=dict(env)
        )
    except OSError as error:
        print(f"ERROR: cannot start manage.py {args[0]}: {error}", file=sys.stderr)
        return 1
    if forward_signals:
        state["child"] = child
        # A signal recorded before the child was registered was not forwarded: deliver it now.
        if state["signal"]:
            child.send_signal(state["signal"])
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


def terminate(manage_py: Path, name: str, fd: int, timeout: float, state: dict) -> bool:
    """True only when terminate_backends confirms no backend of the token is left."""
    args = ("terminate_backends", "--application-name", name, "--timeout", str(CLEANUP_BACKEND_TIMEOUT))
    # Not forwarded: a second signal would stop the cleanup midway and leave the fence active.
    return (
        run_phase(
            manage_py,
            args,
            fd,
            timeout,
            state,
            {**os.environ, "PGAPPNAME": CLEANUP_APPNAME},
            forward_signals=False,
        )
        == 0
    )


def cleanup(manage_py: Path, name: str, fd: int, timeout: float, state: dict) -> bool:
    """Terminate the phase's backends. True only when terminate_backends confirms none is left."""
    if terminate(manage_py, name, fd, timeout, state):
        return True
    print(f"ERROR: backends of {name} may still run; check pg_stat_activity before the next deploy.", file=sys.stderr)
    return False


def run_fenced(
    fd: int,
    state_fd: int,
    name: str,
    phases: Sequence[tuple[Sequence[str], float]],
    *,
    manage_py: Path,
    cleanup_timeout: float,
    state: dict,
    phase_env: Mapping[str, str],
) -> int:
    active = f"active {name}\n".encode()
    # Proves terminate_backends can run (settings, database, command) while the state is still idle, so a broken
    # configuration fails here without closing the fence. The fresh token matches no backend: nothing is stopped.
    if not terminate(manage_py, name, fd, cleanup_timeout, state):
        print(
            "ERROR: terminate_backends cannot run; nothing was started, the migration state stays idle.",
            file=sys.stderr,
        )
        return 1
    started = False
    code = 0
    try:
        for args, timeout in phases:
            if state["signal"]:
                code = 128 + state["signal"]
                break
            # Written before every child, so a child can never run while the state says idle.
            publish_state(state_fd, active)
            started = True
            status = run_phase(manage_py, args, fd, timeout, state, phase_env)
            if status != 0:
                if state["signal"]:
                    code = 128 + state["signal"]
                else:
                    print(f"ERROR: manage.py {args[0]} failed with status {status}.", file=sys.stderr)
                    code = 1
                break
    except StateError as error:
        # A failed write leaves no child running from this run; anything but idle keeps admission closed.
        print(f"ERROR: {error}\nERROR: {NOT_IDLE}", file=sys.stderr)
        return 1
    if not started:
        return code

    # Still under the lock: the next deploy must not start while this run's backends run.
    if code and not cleanup(manage_py, name, fd, cleanup_timeout, state):
        print(f"ERROR: {NOT_IDLE}", file=sys.stderr)
        return code
    try:
        restore_idle(state_fd, active)
    except StateError as error:
        print(f"ERROR: {error}\nERROR: {NOT_IDLE}", file=sys.stderr)
        return 1
    return code


def main(
    argv: Sequence[str] | None = None,
    *,
    lock_path: Path = DEFAULT_LOCK,
    state_path: Path = DEFAULT_STATE,
    manage_py: Path = MANAGE_PY,
    require_mount: bool = True,
    timeouts: tuple[float, float] = PHASE_TIMEOUTS,
    cleanup_timeout: float = CLEANUP_TIMEOUT,
    lock_wait: float = LOCK_WAIT,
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

    wait_started = time.monotonic()
    try:
        fd = wait_for_lock(lock_path, require_mount=require_mount, lock_wait=lock_wait, state=state)
    except LockBusy:
        print("Deploy pipeline lock busy: nothing run.", file=sys.stderr)
        return CONTENTION
    except LockError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    if fd is None:
        return 128 + state["signal"]
    waited = int(time.monotonic() - wait_started)

    try:
        state_fd = open_state(state_path, require_mount=require_mount)
    except StateError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        os.close(fd)
        return 1

    name = APP_PREFIX + uuid.uuid4().hex[:12]
    phase_env = {**os.environ, "PGAPPNAME": name}
    drain_args = ("wait_for_import_drain", "--timeout", str(DRAIN_TIMEOUT - waited))
    phases = [] if options.skip_import_drain else [(drain_args, timeouts[0] - waited)]
    phases.append((MIGRATE_ARGS, timeouts[1]))
    try:
        return run_fenced(
            fd,
            state_fd,
            name,
            phases,
            manage_py=manage_py,
            cleanup_timeout=cleanup_timeout,
            state=state,
            phase_env=phase_env,
        )
    finally:
        os.close(state_fd)
        os.close(fd)


if __name__ == "__main__":
    sys.exit(main())
