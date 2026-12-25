import subprocess
from pathlib import Path

from gunicorn.config import Config

ROOT = Path(__file__).parents[2]


def start_script_parts():
    return (ROOT / "scripts/start-server.sh").read_text().split("exec gunicorn ", 1)


def gunicorn_options():
    args = subprocess.check_output(["bash", "-c", r"printf '%s\0' " + start_script_parts()[1]], env={}, text=True)
    return Config().parser().parse_args(args.rstrip("\0").split("\0"))


def test_access_log_appends_request_duration_to_gunicorn_default():
    options = gunicorn_options()

    assert options.accesslog == "-"
    assert options.access_log_format == f"{Config().access_log_format} duration_seconds=%(L)s"


def test_web_workers_return_freed_memory_and_load_the_gunicorn_config():
    before_exec = start_script_parts()[0].splitlines()

    assert "export MALLOC_TRIM_THRESHOLD_=131072 MALLOC_MMAP_THRESHOLD_=131072" in before_exec
    assert (ROOT / gunicorn_options().config).is_file()
