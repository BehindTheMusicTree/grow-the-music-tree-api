from django.db import migrations

TABLE = "grow_song_search"
# The best ranked songs, read first by the title prefix and word tiers (`SongSearchManager.HEAD_RANK_MIN`, whose
# threshold these predicates must match): about 13,000 rows.
INDEXES = {
    "grow_song_search_head_title_idx": (
        '(title_key COLLATE "C", rank_score DESC, track_id) INCLUDE (has_genre, playable) WHERE rank_score >= 2200'
    ),
    "grow_song_search_head_gin": "USING gin (document) WHERE rank_score >= 2200",
}


def _forwards(apps, schema_editor):
    for name, definition in INDEXES.items():
        # An interrupted concurrent build leaves an INVALID index that IF NOT EXISTS would keep, so drop it first.
        with schema_editor.connection.cursor() as cursor:
            cursor.execute("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)", [name])
            row = cursor.fetchone()
        if row is not None and not row[0]:
            schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
        schema_editor.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {TABLE} {definition}")


def _backwards(apps, schema_editor):
    for name in INDEXES:
        schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")


class Migration(migrations.Migration):
    # CONCURRENTLY cannot run in a transaction; grow_song_search is ~32M rows, so a plain build would block writes.
    atomic = False

    dependencies = [
        ("grow", "0248_alter_curationreviewitem_reason"),
    ]

    operations = [migrations.RunPython(_forwards, _backwards)]
