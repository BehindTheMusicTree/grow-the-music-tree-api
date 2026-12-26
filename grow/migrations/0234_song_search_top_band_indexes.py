from django.db import migrations

TABLE = "grow_song_search"
INDEXES = {
    # The word tier's first read (`SongSearchManager.TOP_BAND`, whose predicate this must match): about 3.5% of the rows.
    "grow_song_search_top_gin": "USING gin (document) WHERE playable OR rank_score >= 1500",
    # Title tiers of a `playable=true` search, without reading the unplayable titles.
    "grow_song_search_playable_title_idx": '(title_key COLLATE "C", rank_score DESC, track_id) WHERE playable',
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
        ("grow", "0233_curation_entity_kind_subdivision"),
    ]

    operations = [migrations.RunPython(_forwards, _backwards)]
