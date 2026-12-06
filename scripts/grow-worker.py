import json
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

logger = logging.getLogger("grow.worker.supervisor")
STATUS = Path(os.environ.get("GROW_WORKER_STATUS", "/tmp/grow-worker-status.json"))
STARTUP_SECONDS = 90
STOP_SECONDS = 8


def current_status(pid: int | None = None) -> tuple[str, float, int | None] | None:
    try:
        data = json.loads(STATUS.read_text())
        if pid is not None and (data["pid"] != pid or data["parent"] != os.getpid()):
            return None
        if min(data["pid"], data["parent"]) < 1 or data["phase"] not in {"idle", "dispatch"}:
            return None
        os.kill(data["pid"], 0)
        os.kill(data["parent"], 0)
        return data["phase"], float(data["deadline"]), data["job"]
    except OSError, ValueError, KeyError, TypeError:
        return None


def supervise() -> None:
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    delay = 1.0
    while not stopping:
        STATUS.unlink(missing_ok=True)
        started = time.monotonic()
        child = subprocess.Popen([sys.executable, "manage.py", "run_grow_worker", "--status-file", str(STATUS)])
        phase, job, reason = "startup", None, "exit"
        while not stopping and child.poll() is None:
            phase, deadline, job = current_status(child.pid) or ("startup", started + STARTUP_SECONDS, None)
            if time.monotonic() >= deadline:
                reason = "deadline"
                logger.error("worker_child_deadline pid=%s phase=%s job=%s", child.pid, phase, job)
                child.kill()
                break
            time.sleep(1)
        if stopping and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=STOP_SECONDS)
            except subprocess.TimeoutExpired:
                child.kill()
        code = child.wait()
        STATUS.unlink(missing_ok=True)
        if not stopping:
            logger.warning(
                "worker_child_exit pid=%s exit_code=%s phase=%s job=%s reason=%s", child.pid, code, phase, job, reason
            )
            delay = 1.0 if time.monotonic() - started > STARTUP_SECONDS else min(30, delay * 2)
            until = time.monotonic() + delay
            while not stopping and time.monotonic() < until:
                time.sleep(0.25)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    if sys.argv[1:] == ["--health"]:
        status = current_status()
        sys.exit(0 if status is not None and time.monotonic() < status[1] else 1)
    if os.environ.get("GROW_BACKGROUND_BACKEND", "legacy") == "legacy":
        os.execv(sys.executable, [sys.executable, "manage.py", "qcluster"])
    if os.environ["GROW_BACKGROUND_BACKEND"] != "postgres":
        sys.exit("GROW_BACKGROUND_BACKEND must be legacy or postgres")
    supervise()
