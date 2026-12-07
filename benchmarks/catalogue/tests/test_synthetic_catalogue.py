"""Shape and determinism of the synthetic catalogue generator (needs a migrated, empty PostgreSQL database)."""

import json
import os
import subprocess
import unittest
from pathlib import Path

SYNTHETIC = Path(__file__).resolve().parents[1] / "synthetic"
PROFILE = json.loads((SYNTHETIC / "profile.json").read_text())
URL = os.environ.get("GROW_SYNTHETIC_DATABASE_URL")
DIVISOR = 1000
TOLERANCE = 1.5
ROOTS = "grow_artist, grow_album, grow_criteria, the_music_tree_genre_kit_playlist, the_music_tree_genre_kit_track"

FINGERPRINT_SQL = """
SELECT md5(concat_ws('|',
  (SELECT string_agg(parent_id::text, ',' ORDER BY uuid) FROM grow_criteria),
  (SELECT string_agg(genre_id::text, ',' ORDER BY uuid) FROM the_music_tree_genre_kit_track),
  (SELECT string_agg(artist_id::text, ',' ORDER BY track_id, artist_id) FROM the_music_tree_genre_kit_track_artists)))
"""

SHAPE_SQL = """
SELECT json_build_object(
  'tracks', (SELECT count(*) FROM the_music_tree_genre_kit_track),
  'untagged', (SELECT count(*) FROM the_music_tree_genre_kit_track WHERE genre_id IS NULL),
  'top_genre', (SELECT max(c) FROM (SELECT count(*) c FROM the_music_tree_genre_kit_track
                                    WHERE genre_id IS NOT NULL GROUP BY genre_id) t),
  'top_artist', (SELECT max(c) FROM (SELECT count(*) c FROM the_music_tree_genre_kit_track_artists
                                     GROUP BY artist_id) t),
  'genre_type_rows', (SELECT count(*) FROM grow_criteria c JOIN the_music_tree_genre_kit_criteriatype t
                      ON t.id = c.type_id WHERE t.label = 'genre' AND c.type_id = 0),
  'depth', (WITH RECURSIVE up (id, degree) AS (
              SELECT id, 0 FROM grow_criteria WHERE parent_id IS NULL
              UNION ALL SELECT c.id, up.degree + 1 FROM up JOIN grow_criteria c ON c.parent_id = up.id
            ) SELECT max(degree) FROM up),
  'children_max', (SELECT max(c) FROM (SELECT count(*) c FROM grow_criteria GROUP BY parent_id) t
                   WHERE c IS NOT NULL)
)
"""


def psql(sql):
    done = subprocess.run(
        ["psql", URL, "-q", "-At", "-v", "ON_ERROR_STOP=1", "-c", sql], capture_output=True, text=True, check=False
    )
    if done.returncode:
        raise RuntimeError(done.stderr)
    return done.stdout.strip()


def generate():
    psql(f"TRUNCATE {ROOTS} CASCADE")
    done = subprocess.run(
        ["bash", str(SYNTHETIC / "generate.sh"), URL, str(DIVISOR)], capture_output=True, text=True, check=False
    )
    if done.returncode:
        raise RuntimeError(done.stderr)


@unittest.skipUnless(URL, "set GROW_SYNTHETIC_DATABASE_URL to a migrated empty PostgreSQL database")
class SyntheticCatalogueTest(unittest.TestCase):
    def within(self, actual, expected, name):
        self.assertTrue(expected / TOLERANCE <= actual <= expected * TOLERANCE, f"{name}: {actual} vs {expected}")

    def test_shape_follows_the_staging_profile_and_is_deterministic(self):
        generate()
        first = psql(FINGERPRINT_SQL)
        shape = json.loads(psql(SHAPE_SQL))
        generate()
        self.assertEqual(first, psql(FINGERPRINT_SQL))

        graph = PROFILE["genre_graph"]
        self.assertAlmostEqual(
            shape["untagged"] / shape["tracks"], PROFILE["tracks_per_genre"]["untagged_fraction"], delta=0.02
        )
        self.assertEqual(shape["genre_type_rows"], PROFILE["rows"]["genre"])
        # Genre count is not scaled, so the genre-side shares and the graph compare directly with staging.
        tagged = shape["tracks"] - shape["untagged"]
        self.within(
            shape["top_genre"] / tagged,
            PROFILE["tracks_per_genre"]["max"] / PROFILE["tracks_per_genre"]["tagged_tracks"],
            "top genre share",
        )
        self.within(shape["depth"], graph["max_depth"], "graph depth")
        self.within(shape["children_max"], graph["children_max"], "max children")
        # The top artist share depends on the artist count (draw u**2.7 over N artists), so check the closed form
        # at this scale; the staging value itself is checked at full scale by the fidelity run.
        artists = PROFILE["rows"]["artist"] // DIVISOR
        self.within(shape["top_artist"], shape["tracks"] * artists ** (-1 / 2.7), "top artist songs")


if __name__ == "__main__":
    unittest.main()
