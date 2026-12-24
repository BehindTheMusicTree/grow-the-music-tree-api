from django.db import migrations, models
from django.db.models import Q

INDEX = "grow_song_playable_genre_idx"
# Literal on purpose: a migration must not follow later edits of grow.model.song.playable, which would change
# the predicate of already-migrated databases without a migration.
PLAYABLE = Q(youtube_video_id__isnull=False, youtube_unplayable_reason__isnull=True)


def _index() -> models.Index:
    return models.Index(
        fields=["membership_genre", "track"], include=["youtube_region_restriction"], name=INDEX, condition=PLAYABLE
    )


def _forwards(apps, schema_editor):
    model = apps.get_model("grow", "Song")
    # grow_song is ~32M rows: a plain CREATE INDEX would block writes. CONCURRENTLY cannot run in a transaction, and an
    # interrupted build leaves an INVALID index that IF NOT EXISTS would keep, so drop it first.
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)", [INDEX])
        row = cursor.fetchone()
    if row is not None and not row[0]:
        schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
    sql = str(_index().create_sql(model, schema_editor, concurrently=True))
    schema_editor.execute(sql.replace("CREATE INDEX CONCURRENTLY", "CREATE INDEX CONCURRENTLY IF NOT EXISTS", 1))


def _backwards(apps, schema_editor):
    schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("grow", "0230_backfill_genre_classification"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[migrations.AddIndex(model_name="song", index=_index())],
            database_operations=[migrations.RunPython(_forwards, _backwards)],
        ),
    ]
