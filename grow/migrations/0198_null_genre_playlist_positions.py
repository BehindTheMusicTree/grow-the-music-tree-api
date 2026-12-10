# Genre playlists list their members by track id and hold no position (see grow/track/bulk_import/merge.py and
# grow/model/track/TrackManager.py). This clears the positions that membership rows still carry from the play-order
# era. The reverse renumbers them by track id, so the previous code finds the positions it expects.
# The kit index that serves the track-id reads is created by the kit migration this one depends on.
# Non-atomic and batched by id range, one transaction per batch (as 0118 and 0140): staging holds ~3 M positioned
# genre rows, too many for one transaction. A re-run clears only what is left.

from django.db import migrations, transaction

# CriteriaTypePks.GENRE, copied so that the migration does not follow the application enum.
GENRE_TYPE = 0
BATCH = 50_000

REL = "the_music_tree_genre_kit_track_playlist_rel"
CRITERIA_PLAYLIST = "grow_criteria_playlist"

CLEAR_POSITIONS_IN_RANGE = f"""
UPDATE {REL} r SET position = NULL
FROM {CRITERIA_PLAYLIST} cp
WHERE cp.playlist_id = r.playlist_id AND cp.type_id = {GENRE_TYPE} AND r.position IS NOT NULL
AND r.id >= %s AND r.id < %s
"""

RENUMBER_BY_TRACK = f"""
UPDATE {REL} r SET position = o.position FROM (
    SELECT r.id, row_number() OVER (PARTITION BY r.playlist_id ORDER BY r.track_id) AS position
    FROM {REL} r JOIN {CRITERIA_PLAYLIST} cp ON cp.playlist_id = r.playlist_id
    WHERE cp.type_id = {GENRE_TYPE}
) o WHERE r.id = o.id AND r.position IS DISTINCT FROM o.position
"""


def clear_genre_positions(apps, schema_editor):
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT MIN(id), MAX(id) FROM {REL}")
        low, high = cursor.fetchone()
    if low is None:
        return
    for start in range(low, high + 1, BATCH):
        with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
            cursor.execute(CLEAR_POSITIONS_IN_RANGE, [start, start + BATCH])


def renumber_by_track(apps, schema_editor):
    # Rollback only: one statement, as the window needs every playlist's rows at once.
    schema_editor.execute(RENUMBER_BY_TRACK)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("grow", "0197_criteria_tmt_id"),
        ("the_music_tree_genre_kit", "0031_trackplaylistrel_genre_track_idx"),
    ]

    operations = [migrations.RunPython(clear_genre_positions, renumber_by_track)]
