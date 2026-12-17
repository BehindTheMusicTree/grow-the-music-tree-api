import pytest
from django.db import connection

pytestmark = [pytest.mark.django_db(transaction=True)]

COUNTRY_INDEX = "genre_adj_country_lookup"


def test_country_lookup_index_leads_with_country():
    # Global grouped reads select one country before joining nodes; the (node_id, country) key cannot serve that.
    with connection.cursor() as cursor:
        cursor.execute(
            """SELECT i.indisvalid, i.indisready, pg_get_indexdef(i.indexrelid)
            FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
            WHERE c.relname = %s""",
            [COUNTRY_INDEX],
        )
        row = cursor.fetchone()
    assert row is not None, "country lookup index is missing"
    valid, ready, definition = row
    assert valid and ready
    assert "USING btree (country)" in definition
    assert "INCLUDE" not in definition
