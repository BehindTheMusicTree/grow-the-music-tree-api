import os
import tomllib
from pathlib import Path

from grow.middleware_settings import MIDDLEWARE
from grow.rest_framework_settings import JSON_CAMEL_CASE, REST_FRAMEWORK, SPECTACULAR_SETTINGS

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = "fixture-only-not-for-production"

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.postgres",
    "rest_framework",
    "drf_spectacular",
    "django_q",
    "the_music_tree_genre_kit",
    "grow",
]

GROW_BACKGROUND_BACKEND = "legacy"

Q_CLUSTER = {
    "name": "gtmt_api_test",
    "sync": True,
    "timeout": 28800,
    "retry": 30000,
}

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "KEY_PREFIX": "grow",
    }
}

ROOT_URLCONF = "grow.urls"

# Tests and perf connect directly; a test that needs a proxy overrides NUM_PROXIES itself.
REST_FRAMEWORK = {**REST_FRAMEWORK, "NUM_PROXIES": 0}

with open(BASE_DIR / "pyproject.toml", "rb") as _pyproject:
    APP_VERSION = tomllib.load(_pyproject)["project"]["version"]

GIT_COMMIT = os.environ.get("GIT_COMMIT") or None

API_VERSION = "v1"

API_ROOT_BASE = f"{API_VERSION}/"

DATABASES = {
    "default": {
        # The session fixture in tests/conftest.py fills in HOST, PORT, USER and PASSWORD from its container.
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "grow_test",
    }
}

USE_TZ = True

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

DATA_UPLOAD_MAX_MEMORY_SIZE = 20 * 1024 * 1024


PIPELINE_API_KEY = "test-api-key"
CURATION_API_KEY = "test-curation-api-key"

GOOGLE_OAUTH_CLIENT_ID = "test-google-client-id"

ADMIN_GOOGLE_SUB = "test-admin-sub"

YOUTUBE_API_KEY = "test-youtube-api-key"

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
IMPORT_PROGRESS_THREADED = False

# Empty keeps admission inactive until host coordination is provisioned.
WORKLOAD_COORDINATOR_SOCKET = os.environ.get("WORKLOAD_COORDINATOR_SOCKET", "")
