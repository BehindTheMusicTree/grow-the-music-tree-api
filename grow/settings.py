import os
import tomllib
from pathlib import Path
from urllib.parse import urlparse

import dj_database_url
from the_music_tree_api_kit.utils.allowed_hosts import add_loopback_hosts

from grow.middleware_settings import MIDDLEWARE
from grow.rest_framework_settings import JSON_CAMEL_CASE, REST_FRAMEWORK, SPECTACULAR_SETTINGS

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ["SECRET_KEY"]


PIPELINE_API_KEY = os.environ["PIPELINE_API_KEY"]
CURATION_API_KEY = os.environ["CURATION_API_KEY"]

GOOGLE_OAUTH_CLIENT_ID = os.environ["GOOGLE_OAUTH_CLIENT_ID"]

ADMIN_GOOGLE_SUB = os.environ["ADMIN_GOOGLE_SUB"]

YOUTUBE_API_KEY = os.environ["YOUTUBE_API_KEY"]

DEBUG = os.environ.get("DEBUG", "false").lower() == "true"

ALLOWED_HOSTS = [h for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h]
add_loopback_hosts(ALLOWED_HOSTS, os.environ.get("APP_PORT", "8000"))

CORS_ALLOWED_ORIGINS = [o for o in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",") if o]

CORS_ALLOWED_ORIGIN_REGEXES_STR = os.environ.get("CORS_ALLOWED_ORIGIN_REGEXES", "")
CORS_ALLOWED_ORIGIN_REGEXES = [p.strip() for p in CORS_ALLOWED_ORIGIN_REGEXES_STR.split(",") if p.strip()]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.postgres",
    "rest_framework",
    "drf_spectacular",
    "corsheaders",
    "django_q",
    "the_music_tree_genre_kit",
    "grow",
]

ROOT_URLCONF = "grow.urls"

WSGI_APPLICATION = "grow.wsgi.application"

DATABASES = {
    "default": dj_database_url.parse(os.environ["DATABASE_URL"], conn_max_age=600),
}
# The tracks-count subquery's inflated cost estimate makes Postgres JIT-compile the tree query (~3-4 s, ~0.6 s real work).
if DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql":
    DATABASES["default"]["OPTIONS"] = {"options": "-c jit=off"}

_redis_url = urlparse(os.environ["REDIS_URL"])

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": os.environ["REDIS_URL"],
        "KEY_PREFIX": "grow",
    }
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {
        name: {"handlers": ["console"], "level": "INFO"}
        for name in ("grow.bulk_import", "grow.workload", "grow.management.commands.run_grow_worker")
    },
}

# Durable dispatch stays opt-in until both producers and workers have been migrated.
GROW_BACKGROUND_BACKEND = os.environ.get("GROW_BACKGROUND_BACKEND", "legacy")
if GROW_BACKGROUND_BACKEND not in {"legacy", "postgres"}:
    raise ValueError("GROW_BACKGROUND_BACKEND must be legacy or postgres")
if GROW_BACKGROUND_BACKEND == "postgres" and DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql":
    raise ValueError("GROW_BACKGROUND_BACKEND=postgres requires a PostgreSQL DATABASE_URL")

Q_CLUSTER = {
    "name": "gtmt_api",
    # Default workers = CPU count, which forks one Django process per core on a shared, mem-capped VPS.
    "workers": 1,
    # The songs import merge takes ~10 min per 1M songs on Postgres, ~10M songs per full sync; retry must
    # exceed timeout, and max_attempts=1 stops a timed-out import from being re-run (default 0 = retry forever).
    # The first genre graph import (one-shot, ~16M assignments) takes ~5-5.5 h.
    "timeout": 28800,
    "retry": 30000,
    "max_attempts": 1,
    "redis": {
        "host": _redis_url.hostname,
        "port": _redis_url.port or 6379,
        "password": _redis_url.password,
        "db": int((_redis_url.path or "/0").lstrip("/") or 0),
    },
}

AUTH_PASSWORD_VALIDATORS = []

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# The pipeline's songs import body outgrew Django's 2.5 MiB default (~2.8 MB at 11k songs).
DATA_UPLOAD_MAX_MEMORY_SIZE = 20 * 1024 * 1024


with open(BASE_DIR / "pyproject.toml", "rb") as _pyproject:
    APP_VERSION = tomllib.load(_pyproject)["project"]["version"]

GIT_COMMIT = os.environ.get("GIT_COMMIT") or None

API_VERSION = "v1"

API_ROOT_BASE = f"{API_VERSION}/"

CRITERIA_MODEL = "grow.Criteria"
TRACK_MODEL = "grow.Song"
ARTIST_MODEL = "grow.Artist"
ALBUM_MODEL = "grow.Album"

PAGINATION_PAGE_SIZE_DEFAULT = 30
PAGINATION_PAGE_SIZE_MAX = 100

CRITERIA_TYPE_LABEL_LEN_MAX = 255
CRITERIA_NAME_LEN_MAX = 256
CRITERIA_TREE_IMPORT_MAX_ROOT_COUNT = 1000
CRITERIA_TREE_IMPORT_MAX_TOTAL_COUNT = 30000
CRITERIA_TREE_IMPORT_STALE_DELETE_MAX_FRACTION = 0.5

# A running pipeline run request whose poller sent no heartbeat for this long is expired.
PIPELINE_RUN_HEARTBEAT_TIMEOUT_MINUTES = 30

ARTIST_NAME_LEN_MAX = 2048
ALBUM_NAME_LEN_MAX = 2048
MANUAL_PLAYLIST_NAME_LEN_MAX = 256
TRACK_TITLE_LEN_MAX = 2048
TRACK_TRACK_NUMBER_MAX = 1000
TRACK_RATING_VALUE_MAX = 10
LANGUAGE_LEN_MAX = 3
SONG_YOUTUBE_VIDEO_ID_LEN_MAX = 11

# An empty token leaves direct/internal requests with unknown viewer country.
VIEWER_CONTEXT_TOKEN = os.environ.get("VIEWER_CONTEXT_TOKEN", "")
# Tests with outer transactions use synchronous telemetry; concurrency tests enable the reporter thread.
IMPORT_PROGRESS_THREADED = True

# Empty keeps admission inactive until host coordination is provisioned.
WORKLOAD_COORDINATOR_SOCKET = os.environ.get("WORKLOAD_COORDINATOR_SOCKET", "")
