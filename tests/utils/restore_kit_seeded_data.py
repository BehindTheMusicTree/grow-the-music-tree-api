from django.contrib.auth.models import User
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType

from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion


def snapshot_kit_seeded_data():
    """
    Captures the exact rows a `TransactionTestCase` flush would otherwise
    permanently destroy, so `restore_kit_seeded_data` can recreate them
    with matching pks right after such a flush.

    `the_music_tree_genre_kit` ships no top-level `models.py`, so Django's test serializer
    (`BaseDatabaseCreation.serialize_db_to_string`, gated on `app_config.models_module is not None`)
    silently skips its tables (`CriteriaType`), even though it DOES capture `auth_user`.
    """
    return {
        "users": list(User.objects.values()),
        "criteria_types": list(CriteriaType.objects.values("pk", "label")),
        "genre_tree_versions": list(GenreTreeVersion.objects.values("pk", "token", "closure_token")),
    }


def restore_kit_seeded_data(snapshot):
    missing_user_rows = [row for row in snapshot["users"] if not User.objects.filter(pk=row["id"]).exists()]
    User.objects.bulk_create([User(**row) for row in missing_user_rows])

    for row in snapshot["criteria_types"]:
        CriteriaType.objects.get_or_create(pk=row["pk"], defaults={"label": row["label"]})

    for row in snapshot["genre_tree_versions"]:
        GenreTreeVersion.objects.get_or_create(
            pk=row["pk"], defaults={"token": row["token"], "closure_token": row["closure_token"]}
        )
