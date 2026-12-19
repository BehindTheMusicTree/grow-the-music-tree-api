import re

from django.conf import settings
from django.core.checks import Error

_MODEL_LABEL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")

_REQUIRED_SETTINGS = [
    "CRITERIA_MODEL",
    "TRACK_MODEL",
    "ARTIST_MODEL",
    "ALBUM_MODEL",
]


def check_swappable_model_settings(app_configs, **kwargs):
    errors = []
    for setting_name in _REQUIRED_SETTINGS:
        value = getattr(settings, setting_name, None)
        if not value or not isinstance(value, str) or not _MODEL_LABEL_RE.match(value):
            errors.append(
                Error(
                    f'settings.{setting_name} must be set to an "app_label.ModelName" string.',
                    id="the_music_tree_genre_kit.E001",
                )
            )
    return errors


def check_track_genre_field(app_configs, **kwargs):
    # Resolved at check time so a misconfigured app fails at startup, not on its first genre write.
    from django.apps import apps

    if not all(getattr(settings, name, None) for name in _REQUIRED_SETTINGS):
        return []
    track_model = apps.get_model(settings.TRACK_MODEL)
    criteria_model = apps.get_model(settings.CRITERIA_MODEL)
    genre_field = getattr(type(track_model.objects), "genre_field", None)
    if not isinstance(genre_field, str) or not genre_field:
        return [
            Error(
                f"{track_model.__name__}.objects must declare genre_field, the name of its foreign key to "
                f"settings.CRITERIA_MODEL.",
                id="the_music_tree_genre_kit.E002",
            )
        ]
    try:
        field = track_model._meta.get_field(genre_field)
    except Exception:
        return [Error(f"{track_model.__name__} has no field {genre_field!r}.", id="the_music_tree_genre_kit.E003")]
    if not field.is_relation or not field.many_to_one or not issubclass(field.related_model, criteria_model):
        return [
            Error(
                f"{track_model.__name__}.{genre_field} must be a ForeignKey to settings.CRITERIA_MODEL.",
                id="the_music_tree_genre_kit.E004",
            )
        ]
    return []
