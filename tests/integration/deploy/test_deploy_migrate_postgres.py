"""A deploy phase killed mid-query must not leave its Postgres backend running (#908).

The client is a real OS process so it can be SIGKILLed the way the Docker CLI kills a one-shot.
"""

import fcntl
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from django.core.management import CommandError, call_command
from django.db import connection

from grow.database_settings import CONNECTION_OPTIONS

pytestmark = [pytest.mark.django_db(transaction=True)]

ROOT = Path(__file__).resolve().parents[3]

CLIENT = """
import os, sys, psycopg
with psycopg.connect(os.environ["CLIENT_URL"], options=sys.argv[1], application_name=sys.argv[2]) as conn:
    conn.execute("SELECT pg_sleep(600)")
"""


def child_env():
    return {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "tests.child_settings",
        "POSTGRES_TEST_DATABASE_URL": database_url().geturl(),
        "GROW_BACKGROUND_BACKEND": "postgres",
        "PYTHONPATH": str(ROOT),
    }


def database_url():
    return urlsplit(os.environ["POSTGRES_TEST_DATABASE_URL"])._replace(path="/" + connection.settings_dict["NAME"])


def backends(application_name):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pid, state FROM pg_stat_activity WHERE application_name = %s AND pid <> pg_backend_pid()",
            [application_name],
        )
        return cursor.fetchall()


def wait_until(predicate, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.2)
    return False


def start_client(application_name):
    env = {**os.environ, "CLIENT_URL": database_url().geturl()}
    return subprocess.Popen(
        [sys.executable, "-c", CLIENT, CONNECTION_OPTIONS, application_name],
        env=env,
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )


def test_killed_client_cancels_its_running_query():
    name = f"grow-test-{uuid.uuid4().hex[:12]}"
    client = start_client(name)
    try:
        assert wait_until(lambda: any(state == "active" for _, state in backends(name)), 30), client.stderr.read()

        client.send_signal(signal.SIGKILL)
        client.wait(timeout=10)

        # Without client_connection_check_interval the backend would run pg_sleep for its full 600 s.
        assert wait_until(lambda: not backends(name), 30), "backend outlived its killed client"
    finally:
        if client.poll() is None:
            client.kill()


def test_terminate_backends_stops_only_the_named_phase():
    target = f"grow-deploy-migrate-{uuid.uuid4().hex[:12]}"
    other = f"grow-test-{uuid.uuid4().hex[:12]}"
    clients = [start_client(target), start_client(other)]
    try:
        assert wait_until(lambda: len(backends(target)) == 1 and len(backends(other)) == 1, 30)

        call_command("terminate_backends", application_name=target, timeout=10, interval=0.2)

        assert wait_until(lambda: not backends(target), 10)
        assert backends(other), "a client outside the deploy-migrate namespace was terminated"
    finally:
        for client in clients:
            if client.poll() is None:
                client.kill()


def test_terminate_backends_refuses_a_name_outside_the_deploy_namespace():
    with pytest.raises(CommandError, match="not a deploy-migrate name"):
        call_command("terminate_backends", application_name="psql", timeout=1)


APPLICATION_NAME_PROBE = """
import django
django.setup()
from django.db import connection
with connection.cursor() as cursor:
    cursor.execute("SELECT current_setting('application_name')")
    print(cursor.fetchone()[0])
"""


def test_django_connections_carry_the_phase_token():
    # The fence finds backends by application_name, which deploy-migrate sets only through PGAPPNAME.
    name = f"grow-deploy-migrate-{uuid.uuid4().hex[:12]}"
    probe = subprocess.run(
        [sys.executable, "-c", APPLICATION_NAME_PROBE],
        env={**child_env(), "PGAPPNAME": name},
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.strip().splitlines()[-1] == name


# A migrate without CONNECTION_OPTIONS, the way an older client would run it: only the cleanup can stop it.
# FAKE_MIGRATE picks the migrate outcome; CLEANUP_FAILS makes terminate_backends report that it could not confirm.
FAKE_MANAGE = """
import os, pathlib, sys
ctl = pathlib.Path(os.environ["CTL"])
command = sys.argv[1]
with (ctl / "appnames.log").open("a") as log:
    log.write(f"{command} {os.environ.get('PGAPPNAME')}\\n")
mode = os.environ.get("FAKE_MIGRATE", "hang")
if command == "wait_for_import_drain":
    sys.exit(0)
if command == "migrate":
    if mode == "fail":
        sys.exit(3)
    if mode == "ok":
        sys.exit(0)
    import psycopg
    with psycopg.connect(os.environ["CLIENT_URL"]) as conn:
        conn.execute("SELECT pg_sleep(600)")
# Fail the cleanup after a migrate, not the preflight that runs before it.
ran_migrate = any(line.startswith("migrate ") for line in (ctl / "appnames.log").read_text().splitlines())
if command == "terminate_backends" and os.environ.get("CLEANUP_FAILS") and ran_migrate:
    sys.exit(1)
os.execv(sys.executable, [sys.executable, os.environ["REAL_MANAGE"], *sys.argv[1:]])
"""

RUNNER = """
import importlib.util, pathlib, sys
spec = importlib.util.spec_from_file_location("deploy_migrate", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
sys.exit(module.main(
    [], lock_path=pathlib.Path(sys.argv[2]), manage_py=pathlib.Path(sys.argv[3]),
    state_path=pathlib.Path(sys.argv[4]), require_mount=False, timeouts=(30.0, 10.0), lock_wait=0.0,
))
"""

NOT_IDLE = "Migration state not confirmed idle; operator recovery required"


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


def deploy_env(tmp_path, **extra):
    ctl = tmp_path / "ctl"
    ctl.mkdir(exist_ok=True)
    fake = tmp_path / "manage.py"
    fake.write_text(FAKE_MANAGE)
    lock = tmp_path / "pipeline.lock"
    lock.touch()
    state = tmp_path / "migration.state"
    state.write_bytes(b"idle\n")
    env = {
        **child_env(),
        "CTL": str(ctl),
        "CLIENT_URL": database_url().geturl(),
        "REAL_MANAGE": str(ROOT / "manage.py"),
        **extra,
    }
    return {"ctl": ctl, "fake": fake, "lock": lock, "state": state, "env": env}


def deploy_popen(deploy, **kwargs):
    return subprocess.Popen(
        [
            sys.executable,
            "-c",
            RUNNER,
            str(ROOT / "scripts" / "deploy-migrate.py"),
            str(deploy["lock"]),
            str(deploy["fake"]),
            str(deploy["state"]),
        ],
        env=deploy["env"],
        cwd=ROOT,
        **kwargs,
    )


def run_deploy(deploy):
    proc = deploy_popen(deploy, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    stdout, stderr = proc.communicate(timeout=300)
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


def migrate_names(deploy):
    log = deploy["ctl"] / "appnames.log"
    if not log.exists():
        return []
    return [line.split(" ", 1)[1] for line in log.read_text().splitlines() if line.startswith("migrate ")]


def stop_leftovers():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name LIKE 'grow-deploy-%'"
        )


def test_deploy_timeout_leaves_no_backend_behind(tmp_path):
    deploy = deploy_env(tmp_path)
    try:
        result = run_deploy(deploy)
        (name,) = migrate_names(deploy)
        assert name.startswith("grow-deploy-migrate-"), name

        assert result.returncode == 1, result.stderr
        assert "migrate timed out" in result.stderr
        assert "may still run" not in result.stderr, result.stderr
        assert not backends(name), "a migrate backend survived the deploy"
        assert not lock_is_held(deploy["lock"])
        assert deploy["state"].read_bytes() == b"idle\n", "confirmed cleanup must restore idle"
    finally:
        stop_leftovers()


def test_failed_cleanup_fences_the_next_deploy(tmp_path):
    # The migrate query outlives its client and cleanup cannot confirm it is gone: the lock is free, but admission stays closed.
    deploy = deploy_env(tmp_path, CLEANUP_FAILS="1")
    try:
        first = run_deploy(deploy)
        (name,) = migrate_names(deploy)
        assert first.returncode == 1, first.stderr
        assert NOT_IDLE in first.stderr
        assert backends(name), "the premise is a query still running"
        assert not lock_is_held(deploy["lock"]), "flock is free: a competitor would get the lock"
        assert deploy["state"].read_bytes() == f"active {name}\n".encode()

        second = run_deploy(deploy)
        assert second.returncode == 1, second.stderr
        assert NOT_IDLE in second.stderr, second.stderr
        assert len(migrate_names(deploy)) == 1, "a second deploy started migrate while the first query runs"
    finally:
        stop_leftovers()


def test_killed_deploy_keeps_the_fence_closed(tmp_path):
    # SIGKILL to the whole group: no cleanup runs at all, the wrapper's own exit path never executes.
    deploy = deploy_env(tmp_path)
    proc = deploy_popen(deploy, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert wait_until(
            lambda: migrate_names(deploy) and any(state == "active" for _, state in backends(migrate_names(deploy)[0])),
            60,
        ), "migrate never became active"
        (name,) = migrate_names(deploy)

        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=30)

        # SIGKILL is delivered asynchronously: the descriptors close in the teardown of the last process, after wait().
        assert wait_until(lambda: not lock_is_held(deploy["lock"]), 30), "the killed deploy kept the lock"
        assert backends(name), "the premise is a query still running after the client died"
        assert deploy["state"].read_bytes() == f"active {name}\n".encode()

        second = run_deploy(deploy)
        assert second.returncode == 1, second.stderr
        assert len(migrate_names(deploy)) == 1, "a second deploy started migrate after a killed one"
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
        stop_leftovers()


def test_successful_deploy_readmits_the_next_one(tmp_path):
    deploy = deploy_env(tmp_path, FAKE_MIGRATE="ok")
    first = run_deploy(deploy)
    assert first.returncode == 0, first.stderr
    assert deploy["state"].read_bytes() == b"idle\n"

    second = run_deploy(deploy)
    assert second.returncode == 0, second.stderr
    assert len(migrate_names(deploy)) == 2


def test_failed_migrate_with_confirmed_cleanup_readmits_the_next_one(tmp_path):
    deploy = deploy_env(tmp_path, FAKE_MIGRATE="fail")
    first = run_deploy(deploy)
    assert first.returncode == 1, first.stderr
    assert deploy["state"].read_bytes() == b"idle\n"

    second = run_deploy(deploy)
    assert second.returncode == 1, second.stderr
    assert len(migrate_names(deploy)) == 2, "the next deploy was refused although cleanup was confirmed"
