# Mirrors ORDERINGS["albumYear"] in grow/filtering/set/song/SongFilterSet.py.
ALBUM_YEAR_SQL = "coalesce(s.first_release_year, CASE WHEN al.year ~ '^[0-9]{4}$' THEN al.year::smallint END)"

# PostgreSQL btree tuples must fit roughly a third of a page, including the UUID tie-breaker and tuple overhead.
TITLE_INDEX_MAX_BYTES = 2048
