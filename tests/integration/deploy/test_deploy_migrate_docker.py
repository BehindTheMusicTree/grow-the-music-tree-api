"""The pipeline lock across containers, as run-coolify-oneshot mounts it: a bind-mounted lock file, the real mount check.

A killed `docker run` client leaves its container, and the lock inside it, alive. Another container probing the same
bind mount must see the lock held until the migrate child exits. Docker Desktop on macOS shares the lock inode
through its VM; if that ever diverges, this test fails there and CI (Linux) remains the reference.
"""

import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "python:3.14-slim-bookworm"
PROBE = (
    "import fcntl, os\n"
    "fd = os.open('/run/deploy-pipeline.lock', os.O_RDONLY)\n"
    "try:\n"
    "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
    "except BlockingIOError:\n"
    "    print('busy')\n"
    "else:\n"
    "    print('free')\n"
)

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="needs the Docker CLI")


@pytest.fixture
def stack(tmp_path):
    app = tmp_path / "app"
    (app / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "deploy-migrate.py", app / "scripts" / "deploy-migrate.py")
    (app / "manage.py").write_text((Path(__file__).parent / "fake_manage.py").read_text())
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    lock = tmp_path / "pipeline.lock"
    lock.touch()
    state = tmp_path / "migration.state"
    state.write_bytes(b"idle\n")
    return {"app": app, "ctl": ctl, "lock": lock, "state": state, "name": f"deploy-migrate-{uuid.uuid4().hex[:8]}"}


def mount(lock: Path) -> str:
    return f"type=bind,src={lock},dst=/run/deploy-pipeline.lock,readonly"


def state_mount(state: Path) -> str:
    return f"type=bind,src={state},dst=/run/deploy-migration.state"


def probe(lock: Path) -> str:
    result = subprocess.run(
        ["docker", "run", "--rm", "--mount", mount(lock), IMAGE, "python3", "-c", PROBE],
        capture_output=True,
        check=False,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def wait_for(path: Path, timeout: float = 120) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        assert time.monotonic() < deadline, f"{path.name} never appeared"
        time.sleep(0.2)


def test_lock_held_by_a_running_migrate_survives_the_client_and_excludes_a_pipeline(stack):
    (stack["ctl"] / "migrate.mode").write_text("block")
    client = subprocess.Popen(
        [
            "docker",
            "run",
            "--rm",
            "--name",
            stack["name"],
            "--mount",
            mount(stack["lock"]),
            "--mount",
            state_mount(stack["state"]),
            "-v",
            f"{stack['app']}:/app:ro",
            "-v",
            f"{stack['ctl']}:/ctl",
            "-e",
            "CTL=/ctl",
            IMAGE,
            "python3",
            "/app/scripts/deploy-migrate.py",
            "--skip-import-drain",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_for(stack["ctl"] / "migrate.started")
        client.kill()
        client.wait(timeout=30)
        assert probe(stack["lock"]) == "busy"
        # The fence is written before migrate starts and is not cleared by a client that was killed.
        assert stack["state"].read_bytes().startswith(b"active grow-deploy-migrate-")

        (stack["ctl"] / "migrate.release").touch()
        deadline = time.monotonic() + 120
        while probe(stack["lock"]) == "busy":
            assert time.monotonic() < deadline, "lock still held after migrate exited"
            time.sleep(1)
    finally:
        subprocess.run(["docker", "rm", "-f", stack["name"]], capture_output=True, check=False, timeout=120)


def test_missing_mount_is_an_error_not_a_deferral(stack):
    # No lock file in the container: the script must fail rather than run unlocked or report contention (75).

    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{stack['app']}:/app:ro",
            IMAGE,
            "python3",
            "/app/scripts/deploy-migrate.py",
        ],
        capture_output=True,
        check=False,
        text=True,
        timeout=300,
    )
    assert result.returncode == 1
    assert "cannot open pipeline lock" in result.stderr
