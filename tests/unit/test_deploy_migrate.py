"""Concurrency of scripts/deploy-migrate.py: the pipeline lock is held from the drain to the end of migrate.

The script runs as a real subprocess; a fake manage.py records its calls and blocks on files (barriers), so the
test can probe the lock while a phase is running. Probing uses a second open file description, which flock
treats as a competitor even within one process.
"""

import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "deploy-migrate.py"

RUNNER = """
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("deploy_migrate", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
sys.exit(module.main(
    json.loads(sys.argv[2]),
    lock_path=__import__("pathlib").Path(sys.argv[3]),
    manage_py=__import__("pathlib").Path(sys.argv[4]),
    require_mount=False,
    timeouts=tuple(json.loads(sys.argv[5])),
    cleanup_timeout=float(sys.argv[6]),
    state_path=__import__("pathlib").Path(sys.argv[7]),
    lock_wait=float(sys.argv[8]),
))
"""

FAKE_MANAGE = """
import json, os, pathlib, signal, sys, time
ctl = pathlib.Path(os.environ["CTL"])
command = sys.argv[1]
with (ctl / "appnames.log").open("a") as log:
    log.write(json.dumps({"args": sys.argv[1:], "appname": os.environ.get("PGAPPNAME")}) + "\\n")
with (ctl / "calls.log").open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
# A mode file lists one mode per call of this command, comma-separated; the last one repeats.
mode_file = ctl / f"{command}.mode"
modes = mode_file.read_text().strip().split(",") if mode_file.exists() else ["ok"]
attempt = sum(1 for line in (ctl / "calls.log").read_text().splitlines() if json.loads(line)[0] == command)
mode = modes[min(attempt, len(modes)) - 1]
if mode.startswith("fail:"):
    sys.exit(int(mode.split(":")[1]))
if mode == "block":
    (ctl / f"{command}.started").touch()
    def on_term(signum, frame):
        (ctl / f"{command}.term").touch()
        sys.exit(143)
    signal.signal(signal.SIGTERM, on_term)
    deadline = time.monotonic() + 20
    while not (ctl / f"{command}.release").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    sys.exit(0 if (ctl / f"{command}.release").exists() else 1)
if mode == "hang":
    time.sleep(60)
sys.exit(0)
"""


@pytest.fixture
def env(tmp_path):
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    manage = tmp_path / "manage.py"
    manage.write_text(FAKE_MANAGE)
    lock = tmp_path / "pipeline.lock"
    lock.touch()
    state = tmp_path / "migration.state"
    state.write_bytes(b"idle\n")
    return {"ctl": ctl, "manage": manage, "lock": lock, "state": state, "tmp": tmp_path}


def set_mode(env, command, mode):
    (env["ctl"] / f"{command}.mode").write_text(mode)


def start(env, argv=(), timeouts=(3000, 3600), lock=None, cleanup_timeout=60, lock_wait=0):
    # Files, not pipes: an orphaned migrate keeps inherited pipes open and would block communicate().
    runs = env["tmp"] / "runs"
    runs.mkdir(exist_ok=True)
    index = len(list(runs.iterdir()))
    out, err = (runs / f"{index}.out").open("w"), (runs / f"{index}.err").open("w")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            RUNNER,
            str(SCRIPT),
            json.dumps(list(argv)),
            str(lock or env["lock"]),
            str(env["manage"]),
            json.dumps(list(timeouts)),
            str(cleanup_timeout),
            str(env["state"]),
            str(lock_wait),
        ],
        env={**os.environ, "CTL": str(env["ctl"])},
        stdout=out,
        stderr=err,
    )
    proc.paths = (runs / f"{index}.out", runs / f"{index}.err")
    return proc


def finish(proc, timeout=30):
    proc.wait(timeout=timeout)
    out_path, err_path = proc.paths
    return out_path.read_text(), err_path.read_text()


def wait_for(path, timeout=20):
    deadline = time.monotonic() + timeout
    while not path.exists():
        assert time.monotonic() < deadline, f"barrier {path.name} never reached"
        time.sleep(0.05)


def wait_for_output(proc, text, timeout=20):
    deadline = time.monotonic() + timeout
    while text not in proc.paths[1].read_text():
        assert time.monotonic() < deadline, f"{text!r} never printed"
        time.sleep(0.05)


def lock_is_held(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def calls(env):
    log = env["ctl"] / "calls.log"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines()]


DRAIN = ["wait_for_import_drain", "--timeout", "2700"]


def app_names(env):
    return [json.loads(line) for line in (env["ctl"] / "appnames.log").read_text().splitlines()]


def app_name(env):
    # The token the deploy gave its phases: the first name that is not the cleanup's own.
    return next(entry["appname"] for entry in app_names(env) if entry["appname"] != "grow-deploy-cleanup")


def cleanup_call(name):
    return ["terminate_backends", "--application-name", name, "--timeout", "45"]


MIGRATE = ["migrate", "--no-input"]


def test_busy_lock_defers_without_running_any_command(env):
    holder = os.open(env["lock"], os.O_RDONLY)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        result = finish(start(env))
    finally:
        os.close(holder)
    assert result[0] == ""
    assert "lock busy" in result[1]
    assert calls(env) == []


def test_lock_released_during_the_wait_runs_every_phase(env):
    holder = os.open(env["lock"], os.O_RDONLY)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        deploy = start(env, lock_wait=30)
        wait_for_output(deploy, "waiting")
        assert calls(env) == []
    finally:
        os.close(holder)
    _, err = finish(deploy)
    assert deploy.returncode == 0, err
    assert "lock obtained" in err
    preflight, drain, migrate = calls(env)
    assert (preflight, migrate) == (cleanup_call(app_name(env)), MIGRATE)
    assert drain[:2] == DRAIN[:2]
    # The time spent waiting for the lock comes out of the drain's budget.
    assert int(DRAIN[2]) - 30 <= int(drain[2]) < int(DRAIN[2])


def test_lock_held_for_the_whole_wait_defers(env):
    holder = os.open(env["lock"], os.O_RDONLY)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        deploy = start(env, lock_wait=1)
        _, err = finish(deploy)
    finally:
        os.close(holder)
    assert deploy.returncode == 75
    assert "lock busy" in err
    assert calls(env) == []
    assert env["state"].read_bytes() == b"idle\n"


def test_sigterm_during_the_wait_runs_nothing(env):
    holder = os.open(env["lock"], os.O_RDONLY)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        deploy = start(env, lock_wait=60)
        wait_for_output(deploy, "waiting")
        deploy.send_signal(signal.SIGTERM)
        finish(deploy)
    finally:
        os.close(holder)
    assert deploy.returncode == 128 + signal.SIGTERM
    assert calls(env) == []
    assert not lock_is_held(env["lock"])


def test_busy_lock_leaves_an_active_state_untouched(env):
    env["state"].write_bytes(b"active grow-deploy-migrate-000000000000\n")
    holder = os.open(env["lock"], os.O_RDONLY)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        result = finish(start(env))
    finally:
        os.close(holder)
    assert "lock busy" in result[1]
    assert env["state"].read_bytes() == b"active grow-deploy-migrate-000000000000\n"
    assert calls(env) == []


def test_non_idle_state_refuses_admission_without_running_anything(env):
    env["state"].write_bytes(b"active grow-deploy-migrate-000000000000\n")
    deploy = start(env)
    _, stderr = finish(deploy)
    assert deploy.returncode == 1
    assert "not idle" in stderr
    assert calls(env) == []
    assert not lock_is_held(env["lock"])


def test_missing_or_symlinked_state_refuses_admission(env):
    env["state"].unlink()
    assert start(env).wait(timeout=30) == 1
    assert calls(env) == []

    target = env["tmp"] / "elsewhere.state"
    target.write_bytes(b"idle\n")
    env["state"].symlink_to(target)
    deploy = start(env)
    assert deploy.wait(timeout=30) == 1
    assert calls(env) == []
    assert not lock_is_held(env["lock"])


def test_concurrent_deploy_is_excluded_during_drain_and_migrate(env):
    set_mode(env, "wait_for_import_drain", "block")
    set_mode(env, "migrate", "block")

    deploy = start(env)
    wait_for(env["ctl"] / "wait_for_import_drain.started")
    assert lock_is_held(env["lock"])
    assert finish(start(env))[1].count("lock busy") == 1

    (env["ctl"] / "wait_for_import_drain.release").touch()
    wait_for(env["ctl"] / "migrate.started")
    assert lock_is_held(env["lock"])
    assert finish(start(env))[1].count("lock busy") == 1

    (env["ctl"] / "migrate.release").touch()
    assert finish(deploy)[0] == ""
    assert deploy.returncode == 0
    assert not lock_is_held(env["lock"])
    assert calls(env) == [cleanup_call(app_name(env)), DRAIN, MIGRATE]


def test_failed_drain_stops_before_migrate(env):
    set_mode(env, "wait_for_import_drain", "fail:1")
    result = finish(start(env))
    assert result[1].count("failed with status 1") == 1
    assert calls(env) == [cleanup_call(app_name(env)), DRAIN, cleanup_call(app_name(env))]
    assert not lock_is_held(env["lock"])


def test_child_contention_status_is_an_error_not_a_deferral(env):
    set_mode(env, "wait_for_import_drain", "fail:75")
    set_mode(env, "migrate", "fail:75")
    deploy = start(env)
    _, err = finish(deploy)
    assert deploy.returncode == 1
    assert "lock busy" not in err
    assert calls(env) == [cleanup_call(app_name(env)), DRAIN, cleanup_call(app_name(env))]


def test_skip_import_drain_runs_only_migrate_and_keeps_the_lock(env):
    set_mode(env, "migrate", "block")
    deploy = start(env, argv=["--skip-import-drain"])
    wait_for(env["ctl"] / "migrate.started")
    assert lock_is_held(env["lock"])
    (env["ctl"] / "migrate.release").touch()
    assert finish(deploy)[0] == ""
    assert deploy.returncode == 0
    assert calls(env) == [cleanup_call(app_name(env)), MIGRATE]


def test_timeout_stops_the_phase_and_releases_the_lock(env):
    set_mode(env, "wait_for_import_drain", "hang")
    result = finish(start(env, timeouts=(1.0, 3600)), timeout=60)
    assert "timed out" in result[1]
    assert calls(env) == [cleanup_call(app_name(env)), DRAIN, cleanup_call(app_name(env))]
    assert not lock_is_held(env["lock"])


def test_sigterm_stops_migrate_and_releases_the_lock(env):
    set_mode(env, "migrate", "block")
    deploy = start(env)
    wait_for(env["ctl"] / "migrate.started")
    deploy.send_signal(signal.SIGTERM)
    finish(deploy)
    assert deploy.returncode == 128 + signal.SIGTERM
    assert (env["ctl"] / "migrate.term").exists()
    assert env["state"].read_bytes() == b"idle\n"
    assert not lock_is_held(env["lock"])


def test_sighup_is_ignored_and_migrate_completes(env):
    set_mode(env, "migrate", "block")
    deploy = start(env, argv=["--skip-import-drain"])
    wait_for(env["ctl"] / "migrate.started")
    deploy.send_signal(signal.SIGHUP)
    time.sleep(0.5)
    assert not (env["ctl"] / "migrate.term").exists()
    (env["ctl"] / "migrate.release").touch()
    finish(deploy)
    assert deploy.returncode == 0


def test_killed_client_keeps_the_lock_while_migrate_lives(env):
    set_mode(env, "migrate", "block")
    deploy = start(env, argv=["--skip-import-drain"])
    wait_for(env["ctl"] / "migrate.started")
    deploy.kill()
    deploy.wait(timeout=30)
    assert lock_is_held(env["lock"])
    (env["ctl"] / "migrate.release").touch()
    deadline = time.monotonic() + 20
    while lock_is_held(env["lock"]):
        assert time.monotonic() < deadline, "lock still held after migrate exited"
        time.sleep(0.1)


def test_missing_lock_file_fails_and_is_not_created(env):
    missing = env["tmp"] / "absent.lock"
    result = finish(start(env, lock=missing))
    assert "ERROR" in result[1]
    assert not missing.exists()
    assert calls(env) == []


def test_lock_directory_fails(env):
    result = finish(start(env, lock=env["tmp"]))
    assert "ERROR" in result[1]
    assert calls(env) == []


def test_mount_check_rejects_a_plain_file_by_default(env):
    result = subprocess.run(
        [sys.executable, str(SCRIPT)], capture_output=True, text=True, check=False, timeout=30, cwd=env["tmp"]
    )
    assert result.returncode == 1
    assert "ERROR" in result.stderr


def test_success_runs_every_phase_under_one_name_after_a_preflight(env):
    result = finish(start(env))
    assert result[0] == "" and result[1] == ""
    name = app_name(env)
    assert name.startswith("grow-deploy-migrate-") and len(name) == len("grow-deploy-migrate-") + 12
    assert [entry["appname"] for entry in app_names(env)] == ["grow-deploy-cleanup", name, name]
    assert calls(env) == [cleanup_call(name), DRAIN, MIGRATE]


def test_failed_migrate_cleans_up_under_the_lock(env):
    set_mode(env, "migrate", "fail:1")
    set_mode(env, "terminate_backends", "ok,block")
    deploy = start(env)
    wait_for(env["ctl"] / "terminate_backends.started")
    assert lock_is_held(env["lock"])

    (env["ctl"] / "terminate_backends.release").touch()
    assert deploy.wait(timeout=30) == 1
    assert not lock_is_held(env["lock"])
    assert app_names(env)[-1]["appname"] == "grow-deploy-cleanup"


def test_failed_cleanup_keeps_the_phase_status_and_says_so(env):
    set_mode(env, "wait_for_import_drain", "fail:1")
    set_mode(env, "terminate_backends", "ok,fail:1")
    _, err = finish(start(env))
    assert "may still run" in err
    assert calls(env) == [cleanup_call(app_name(env)), DRAIN, cleanup_call(app_name(env))]
    assert not lock_is_held(env["lock"])


def test_hung_cleanup_is_stopped_and_reported(env):
    set_mode(env, "migrate", "fail:1")
    set_mode(env, "terminate_backends", "ok,hang")
    _, err = finish(start(env, cleanup_timeout=5.0), timeout=60)
    assert "may still run" in err
    assert not lock_is_held(env["lock"])


def test_unusable_cleanup_is_caught_before_the_fence_closes(env):
    set_mode(env, "terminate_backends", "fail:1")
    deploy = start(env)
    _, err = finish(deploy)
    assert deploy.returncode == 1
    assert "nothing was started" in err
    assert calls(env) == [cleanup_call(calls(env)[0][2])]
    assert env["state"].read_bytes() == b"idle\n"
    assert not lock_is_held(env["lock"])


def test_signal_during_cleanup_does_not_stop_it(env):
    set_mode(env, "migrate", "fail:1")
    set_mode(env, "terminate_backends", "ok,block")
    deploy = start(env)
    wait_for(env["ctl"] / "terminate_backends.started")
    deploy.send_signal(signal.SIGTERM)
    # Give the relay time to record the signal before cleanup is released.
    time.sleep(0.5)
    (env["ctl"] / "terminate_backends.release").touch()
    finish(deploy)
    assert deploy.returncode == 1
    assert not (env["ctl"] / "terminate_backends.term").exists()
    assert env["state"].read_bytes() == b"idle\n"
    assert not lock_is_held(env["lock"])
