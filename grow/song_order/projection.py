from .keys import ALBUM_YEAR_SQL

TABLE = "grow_song_order"
STATE_TABLE = "grow_song_order_state"
COLUMNS = "song_id, title, album_year"
PROJECTION = f"""SELECT s.track_id AS song_id, t.title, {ALBUM_YEAR_SQL} AS album_year
FROM grow_song s
JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id
LEFT JOIN grow_album al ON al.uuid = t.album_id"""


def lock_if_live(cursor) -> bool:
    # The rebuild holds EXCLUSIVE on this table until the swap and ready flag commit together.
    cursor.execute(f"LOCK TABLE {TABLE} IN ROW EXCLUSIVE MODE")
    cursor.execute(f"SELECT EXISTS (SELECT 1 FROM {STATE_TABLE} WHERE id = 1 AND ready)")
    return cursor.fetchone()[0]


def upsert(song_ids_sql: str) -> str:
    return f"""INSERT INTO {TABLE} ({COLUMNS})
{PROJECTION}
WHERE s.track_id IN ({song_ids_sql})
ORDER BY s.track_id
ON CONFLICT (song_id) DO UPDATE SET title = EXCLUDED.title, album_year = EXCLUDED.album_year
WHERE ({TABLE}.title, {TABLE}.album_year) IS DISTINCT FROM (EXCLUDED.title, EXCLUDED.album_year)"""


def delete(song_ids_sql: str) -> str:
    return f"DELETE FROM {TABLE} WHERE song_id IN ({song_ids_sql})"


def songs_of_albums(album_ids_sql: str) -> str:
    return f"SELECT uuid FROM the_music_tree_genre_kit_track WHERE album_id IN ({album_ids_sql})"


DRIFT = f"""SELECT
    count(*) FILTER (WHERE p.song_id IS NULL),
    count(*) FILTER (WHERE e.song_id IS NULL),
    count(*) FILTER (WHERE e.song_id IS NOT NULL AND p.song_id IS NOT NULL
                     AND (e.title, e.album_year) IS DISTINCT FROM (p.title, p.album_year))
FROM ({PROJECTION}) e FULL JOIN {TABLE} p USING (song_id)"""
