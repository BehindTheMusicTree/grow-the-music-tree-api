from django.db import models

# Mirrors ORDERINGS["albumYear"] in grow/filtering/set/song/SongFilterSet.py.
ALBUM_YEAR_SQL = "coalesce(s.first_release_year, CASE WHEN al.year ~ '^[0-9]{4}$' THEN al.year::smallint END)"

# PostgreSQL btree tuples must fit roughly a third of a page, including the UUID tie-breaker and tuple overhead.
TITLE_INDEX_MAX_BYTES = 2048


def title_bytes() -> models.Func:
    """The expression of the partial title indexes: a query must spell it the same way to use them."""
    return models.Func("title", function="OCTET_LENGTH", output_field=models.IntegerField())
