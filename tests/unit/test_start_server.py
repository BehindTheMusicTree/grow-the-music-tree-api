import subprocess
from pathlib import Path

from gunicorn.config import Config


def test_access_log_appends_request_duration_to_gunicorn_default():
    script = (Path(__file__).parents[2] / "scripts/start-server.sh").read_text()
    command = script.split("exec gunicorn ", 1)[1]
    args = subprocess.check_output(["bash", "-c", r"printf '%s\0' " + command], env={}, text=True)
    config = Config()
    options = config.parser().parse_args(args.rstrip("\0").split("\0"))

    assert options.accesslog == "-"
    assert options.access_log_format == f"{config.access_log_format} duration_seconds=%(L)s"
