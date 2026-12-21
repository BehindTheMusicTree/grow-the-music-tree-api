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


# A migrate without CONNECTION_OPTIONS, the way an older client would run it: only the cleanup can stop it.
FAKE_MANAGE = """
import os, pathlib, sys
ctl = pathlib.Path(os.environ["CTL"])
command = sys.argv[1]
(ctl / "appnames.log").open("a").write(f"{command} {os.environ.get('PGAPPNAME')}\\n")
if command == "wait_for_import_drain":
    sys.exit(0)
if command == "migrate":
    import psycopg
    with psycopg.connect(os.environ["CLIENT_URL"]) as conn:
        conn.execute("SELECT pg_sleep(600)")
os.execv(sys.executable, [sys.executable, os.environ["REAL_MANAGE"], *sys.argv[1:]])
"""

RUNNER = """
import importlib.util, json, pathlib, sys
spec = importlib.util.spec_from_file_location("deploy_migrate", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
sys.exit(module.main(
    [], lock_path=pathlib.Path(sys.argv[2]), manage_py=pathlib.Path(sys.argv[3]),
    require_mount=False, timeouts=(30.0, 2.0),
))
"""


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


def test_deploy_timeout_leaves_no_backend_behind(tmp_path):
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    fake = tmp_path / "manage.py"
    fake.write_text(FAKE_MANAGE)
    lock = tmp_path / "pipeline.lock"
    lock.touch()
    env = {
        **child_env(),
        "CTL": str(ctl),
        "CLIENT_URL": database_url().geturl(),
        "REAL_MANAGE": str(ROOT / "manage.py"),
    }
    try:
        result = subprocess.run(
            [sys.executable, "-c", RUNNER, str(ROOT / "scripts" / "deploy-migrate.py"), str(lock), str(fake)],
            env=env,
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        name = (ctl / "appnames.log").read_text().split("migrate ")[1].strip()
        assert name.startswith("grow-deploy-migrate-"), name

        assert result.returncode == 1, result.stderr
        assert "migrate timed out" in result.stderr
        assert "may still run" not in result.stderr, result.stderr
        assert not backends(name), "a migrate backend survived the deploy"
        assert not lock_is_held(lock)
    finally:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name LIKE 'grow-deploy-%'"
            )
