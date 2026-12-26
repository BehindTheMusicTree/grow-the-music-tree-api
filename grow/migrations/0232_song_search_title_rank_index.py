from django.db import migrations

TABLE = "grow_song_search"
OLD_INDEX = "grow_song_search_title_key_c"
NEW_INDEX = "grow_song_search_title_rank_idx"
# Orders an exact match by rank without a sort, and covers both title tiers (`has_genre` is their genre filter).
NEW_DEFINITION = '(title_key COLLATE "C", rank_score DESC, track_id) INCLUDE (has_genre)'
OLD_DEFINITION = '(title_key COLLATE "C")'

# Absolute thresholds, as in 0066: at ~30M rows the default scale factors are never reached by nightly merges, and the
# title tiers need an up to date visibility map to stay index-only.
AUTOVACUUM = {
    "autovacuum_vacuum_scale_factor": 0,
    "autovacuum_vacuum_threshold": 200000,
    "autovacuum_analyze_scale_factor": 0,
    "autovacuum_analyze_threshold": 100000,
    "autovacuum_vacuum_insert_scale_factor": 0,
    "autovacuum_vacuum_insert_threshold": 200000,
}


def _create_index(schema_editor, name, definition):
    # An interrupted concurrent build leaves an INVALID index that IF NOT EXISTS would keep, so drop it first.
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)", [name])
        row = cursor.fetchone()
    if row is not None and not row[0]:
        schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    schema_editor.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {TABLE} {definition}")


def _forwards(apps, schema_editor):
    # The new index exists before the old one goes, so title searches are always served.
    _create_index(schema_editor, NEW_INDEX, NEW_DEFINITION)
    schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {OLD_INDEX}")
    settings = ", ".join(f"{name} = {value}" for name, value in AUTOVACUUM.items())
    schema_editor.execute(f"ALTER TABLE {TABLE} SET ({settings})")


def _backwards(apps, schema_editor):
    _create_index(schema_editor, OLD_INDEX, OLD_DEFINITION)
    schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {NEW_INDEX}")
    schema_editor.execute(f"ALTER TABLE {TABLE} RESET ({', '.join(AUTOVACUUM)})")


class Migration(migrations.Migration):
    # CONCURRENTLY cannot run in a transaction; grow_song_search is ~32M rows, so a plain build would block writes.
    atomic = False

    dependencies = [
        ("grow", "0231_song_playable_genre_index"),
    ]

    operations = [migrations.RunPython(_forwards, _backwards)]
