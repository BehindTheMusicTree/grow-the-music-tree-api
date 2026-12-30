from django.db import migrations

# Name starts read by popularity bucket (`ArtistManager.search`, whose expressions these must match). Raw SQL like the
# trigram indexes: no model state.
NAME = "grow_artist_search_name_idx"
DEFINITION = '(least(length(recording_count::text), 4), folded_name COLLATE "C")'


def _forwards(apps, schema_editor):
    # An interrupted concurrent build leaves an INVALID index that IF NOT EXISTS would keep, so drop it first.
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)", [NAME])
        row = cursor.fetchone()
    if row is not None and not row[0]:
        schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {NAME}")
    schema_editor.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {NAME} ON grow_artist {DEFINITION}")
    # Statistics of the indexed expression.
    schema_editor.execute("ANALYZE grow_artist")


def _backwards(apps, schema_editor):
    schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {NAME}")


class Migration(migrations.Migration):
    # CONCURRENTLY cannot run in a transaction; a plain build would block writes.
    atomic = False

    dependencies = [
        ("grow", "0249_song_search_head_indexes"),
    ]

    operations = [migrations.RunPython(_forwards, _backwards)]
