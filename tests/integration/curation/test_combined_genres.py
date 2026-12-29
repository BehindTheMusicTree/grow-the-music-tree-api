import pytest
from django.urls import reverse
from rest_framework import status

from grow.curation.local_genres import held_local_genres
from grow.curation.rows import InvalidRow
from grow.curation.rule_set import find_rule_set_violations
from grow.genre_graph.service import _live_local_names, song_genre
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from grow.model.song.Song import Song
from tests.integration.curation.test_place_anchorings import COUNTRY, EXPORT, GENRE, TestCase, _nested_regions
from tests.utils.song_graph import install_song_graph

SONG_ORIGINS = "song_origins"
TARGETS = "combined_genre_targets"
TARGET = "Q8341"
OVERVIEW = "LOCAL:region-france"
COMBINED = "LOCAL:combined-q142-q11399"
MBID = "11111111-1111-4111-8111-111111111111"


def _origin(place_id: str = COUNTRY) -> dict:
    return {
        "musicbrainz_recording_id": MBID,
        "place_id": place_id,
        "decision_id": "d-origin",
        "decision_source": "gold",
        "reason": "testing",
    }


def _target(item_id: str = GENRE, target_item_id: str = TARGET, place_id: str = COUNTRY) -> dict:
    return {"item_id": item_id, "place_id": place_id, "target_item_id": target_item_id, "reason": "testing"}


class CombinedTestCase(TestCase):
    def _post(self, list_name: str, row: dict):
        return self.api_client.post(
            path=reverse("curation-entries", kwargs={"list_name": list_name}), data={"row": row}, format="json"
        )

    def _assert_refused(self, response, text: str) -> None:
        assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content
        assert text in str(response.json()), response.json()


class TestSongOrigins(CombinedTestCase):
    def test_create_then_exported(self):
        self._sync(_nested_regions())

        assert self._post(SONG_ORIGINS, _origin()).status_code == status.HTTP_201_CREATED

        assert self.api_client.get(path=EXPORT).json()[SONG_ORIGINS] == [_origin()]

    def test_no_origin_then_accepted_without_region_map(self):
        assert self._post(SONG_ORIGINS, _origin("")).status_code == status.HTTP_201_CREATED

        assert self.api_client.get(path=EXPORT).json()[SONG_ORIGINS] == [_origin("")]

    def test_unknown_place_then_refused(self):
        self._sync(_nested_regions())

        self._assert_refused(self._post(SONG_ORIGINS, _origin("Q999999991")), "Unknown place Q999999991")

    def test_second_row_of_a_song_then_refused(self):
        self._sync(_nested_regions())
        assert self._post(SONG_ORIGINS, _origin()).status_code == status.HTTP_201_CREATED

        self._assert_refused(self._post(SONG_ORIGINS, _origin("")), "already exists in song_origins")


class TestCombinedGenreTargets(CombinedTestCase):
    def test_create_then_exported(self):
        self._sync(_nested_regions())

        assert self._post(TARGETS, _target()).status_code == status.HTTP_201_CREATED

        assert self.api_client.get(path=EXPORT).json()[TARGETS] == [_target()]

    def test_empty_target_then_accepted(self):
        self._sync(_nested_regions())

        assert self._post(TARGETS, _target(target_item_id="")).status_code == status.HTTP_201_CREATED

    def test_without_region_map_then_refused(self):
        self._assert_refused(self._post(TARGETS, _target()), "No region map imported yet")

    def test_unknown_place_then_refused(self):
        self._sync(_nested_regions())

        self._assert_refused(self._post(TARGETS, _target(place_id="Q999999991")), "Unknown place Q999999991")

    def test_overview_then_refused(self):
        self._sync(_nested_regions())

        self._assert_refused(self._post(TARGETS, _target(item_id=OVERVIEW)), "is an overview")
        self._assert_refused(self._post(TARGETS, _target(target_item_id=OVERVIEW)), "is an overview")

    def test_target_equal_to_item_then_refused(self):
        self._sync(_nested_regions())

        self._assert_refused(self._post(TARGETS, _target(target_item_id=GENRE)), "Must differ from item_id")

    def test_pruned_genre_then_refused(self):
        self._sync(_nested_regions())
        # Ids no seeded rule names, so only the target row refuses the exclusion.
        item, target = "Q999993001", "Q999993002"
        for pruned in (item, target):
            with self.subTest(pruned=pruned):
                CurationEntry.objects.all().delete()
                CurationEntry.objects.upsert("theme_genres", {"item_id": pruned, "reason": "r"})

                with pytest.raises(InvalidRow, match=f"{pruned} is in theme_genres but {TARGETS}"):
                    CurationEntry.objects.upsert(TARGETS, _target(item, target))


class TestCombinedIds(CombinedTestCase):
    def test_declaring_one_then_refused(self):
        row = {
            "item_id": COMBINED,
            "is_overview": False,
            "label": "x",
            "decision_id": "d-add",
            "decision_source": "gold",
            "reason": "r",
        }

        self._assert_refused(self._post("genre_additions", row), "reserved for the combined genres")

    def test_merge_from_one_without_declaration_then_accepted(self):
        CurationEntry.objects.upsert(
            "genre_merges",
            {
                "source_item_id": COMBINED,
                "target_item_id": GENRE,
                "operation": "merge",
                "decision_id": "d-merge",
                "decision_source": "gold",
                "reason": "r",
            },
        )

        assert find_rule_set_violations(CurationEntry.objects.filter(), GenreEdgeRule.objects.filter()) == []

    def test_is_neither_held_nor_named_by_its_row(self):
        curated, combined = (
            self.model_fixture_factory.create_genre(name, wikidata_id=item_id)
            for name, item_id in (("Curated", "LOCAL:curated"), ("Combined", COMBINED))
        )
        install_song_graph({curated: [], combined: []})
        nodes = [{"id": item_id, "isOverview": False} for item_id in ("LOCAL:curated", COMBINED)]

        assert set(held_local_genres()) == {"LOCAL:curated"}
        assert _live_local_names(nodes, {}) == {"LOCAL:curated": "Curated"}

    def test_is_assignable_to_a_song(self):
        combined = self.model_fixture_factory.create_genre("Combined", wikidata_id=COMBINED)
        song = self.model_fixture_factory.create_song("Song", None, musicbrainz_recording_id=MBID)
        install_song_graph({combined: []})

        response = self.api_client.post(
            path=reverse("song-assign-genre"),
            data={"songs": [str(song.uuid)], "genre": str(combined.uuid)},
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK, response.content
        assert song_genre(Song.objects.get(pk=song.pk)) == combined
