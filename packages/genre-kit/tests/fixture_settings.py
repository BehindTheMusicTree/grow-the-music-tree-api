"""Shared fixture app settings; static checks do not configure a database."""

SECRET_KEY = "fixture-only-not-for-production"

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "rest_framework",
    "the_music_tree_api_kit",
    "the_music_tree_genre_kit",
    "tests.fixture_app",
]

ROOT_URLCONF = "tests.urls"

REST_FRAMEWORK = {
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
}

USE_TZ = True

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

CRITERIA_MODEL = "fixture_app.Criteria"
TRACK_MODEL = "fixture_app.Track"
ARTIST_MODEL = "fixture_app.Artist"
ALBUM_MODEL = "fixture_app.Album"

CRITERIA_NAME_LEN_MAX = 255
CRITERIA_TYPE_LABEL_LEN_MAX = 255
CRITERIA_TREE_IMPORT_MAX_TOTAL_COUNT = 500
CRITERIA_TREE_IMPORT_STALE_DELETE_MAX_FRACTION = 0.5

MANUAL_PLAYLIST_NAME_LEN_MAX = 255

TRACK_TITLE_LEN_MAX = 2048
TRACK_TRACK_NUMBER_MAX = 1000
TRACK_RATING_VALUE_MAX = 10
LANGUAGE_LEN_MAX = 3

PAGINATION_PAGE_SIZE_DEFAULT = 30
PAGINATION_PAGE_SIZE_MAX = 100
