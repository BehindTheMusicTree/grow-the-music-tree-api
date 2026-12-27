import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[2]

# A preloaded master forks the workers: a socket opened or a thread started before the fork would be broken in them.
PROBE = """
import gc, runpy, sys, threading
import grow.wsgi
from django.db import connections

config = runpy.run_path("scripts/gunicorn_conf.py")
assert config["preload_app"] is True
config["when_ready"](None)

assert "grow.view.genre_graph" in sys.modules
assert connections["default"].connection is None
assert threading.enumerate() == [threading.main_thread()], threading.enumerate()
assert gc.get_freeze_count() > 0
"""


def test_preload_loads_the_views_without_a_connection_or_a_thread():
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(ROOT),
        "DJANGO_SETTINGS_MODULE": "grow.settings",
        "WEB_DB_STATEMENT_TIMEOUT_MS": "30000",
        "DATABASE_URL": "postgres://x:x@127.0.0.1:1/x",
        "REDIS_URL": "redis://127.0.0.1:1/0",
        "TRUSTED_PROXY_COUNT": "0",
        "GROW_ENVIRONMENT": "local",
        **dict.fromkeys(
            (
                "SECRET_KEY",
                "PIPELINE_API_KEY",
                "CURATION_API_KEY",
                "GOOGLE_OAUTH_CLIENT_ID",
                "ADMIN_GOOGLE_SUB",
                "YOUTUBE_API_KEY",
            ),
            "x",
        ),
    }

    probe = subprocess.run(
        [sys.executable, "-c", PROBE], env=env, cwd=ROOT, capture_output=True, text=True, timeout=120, check=False
    )

    assert probe.returncode == 0, probe.stderr
