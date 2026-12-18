import re

import pytest
from django.db import connection
from the_music_tree_genre_kit.genre_graph.models import GenreGraphNode

from grow.artist_selection_counts import sql_v1 as sql
from grow.artist_selection_counts.projection import rebuild
from grow.artist_selection_counts.reader import ARTIST_QUERY
from grow.model.criteria.children.genre.Genre import Genre
from tests.utils.ModelFixtureFactory import ModelFixtureFactory

pytestmark = [pytest.mark.django_db(transaction=True)]

# The ready path reads its own buckets, the policy dictionary, the routine definitions and graph nodes. A plan that
# reaches a song, track, credit or attribution table would make an artist's count grow with the catalogue again.
ALLOWED = {sql.BASE, sql.POLICY, sql.STATE, GenreGraphNode._meta.db_table}


def test_ready_artist_read_touches_only_the_projection_and_graph_nodes():
    artist = ModelFixtureFactory(None).create_artist("plan")
    rebuild()
    params = {
        "functions": list(sql.FUNCTIONS),
        "artist": artist.uuid,
        "country": "FR",
        "known": True,
    }
    with connection.cursor() as cursor:
        cursor.execute(f"EXPLAIN (COSTS OFF) {ARTIST_QUERY}", params)
        plan = "\n".join(row[0] for row in cursor.fetchall())
    # Table scans only: function scans (unnest, jsonb_each_text) name a routine, not a relation.
    relations = set(re.findall(r"(?<!Function )Scan(?: \w+)? on (\w+)", plan))
    assert sql.BASE in relations, plan
    assert relations <= ALLOWED, plan
