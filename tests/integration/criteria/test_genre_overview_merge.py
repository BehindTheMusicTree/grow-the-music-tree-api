import json
from uuid import uuid4

from django.urls import reverse
from rest_framework import status
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_genre_kit.genre_graph.models import GenreGraphDataset

from grow.curation.admin_rules import upsert_admin_rule
from grow.curation.place_anchoring import load_place_graph
from grow.genre_graph.models import GenreClassificationParent
from grow.genre_graph.service import DATASET_KEY, song_genre
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.history.HistoryEntry import HistoryEntry
from tests.integration.region_map.test_region_map import _index, _region, _snapshot
from tests.utils.AppTestCase import AppTestCase
from tests.utils.essential_songs import add_essential_song
from tests.utils.song_graph import install_song_graph

MB_ID = "11111111-1111-4111-8111-111111111111"
LOCAL = "LOCAL:region-q41"
TARGET = "Q1139787"
OTHER = "Q1465419"


class TestCase(AppTestCase):
    def setUp(self):
        super().setUp()
        GenreTreeVersion.objects.get_or_create(pk=1, defaults={"token": uuid4(), "closure_token": uuid4()})
        factory = self.model_fixture_factory
        self.root = factory.create_genre("Music", wikidata_id="Q638")
        self.source = factory.create_genre("music of Greece (generated)", wikidata_id=LOCAL, parent=self.root)
        self.target = factory.create_genre("music of Greece", wikidata_id=TARGET, parent=self.root)
        self.child = factory.create_genre("Child", parent=self.source)
        self.song = factory.create_song("Song", None, musicbrainz_recording_id=MB_ID)
        add_essential_song(self.source, self.song)

    def _install(self):
        install_song_graph(
            {self.root: [], self.target: [], self.source: [self.song], self.child: []},
            classifications=[(self.target, self.root), (self.source, self.root), (self.child, self.source)],
            identities={self.source: LOCAL, self.target: TARGET},
        )
        self.source.refresh_from_db()
        self.target.refresh_from_db()

    def _alert(self, **evidence):
        CurationReviewItem.objects.create(
            column="item_id",
            item_id=LOCAL,
            reason=CurationReviewItem.Reason.SYNTHETIC_OVERVIEW_SUPERSEDED,
            evidence={"regionId": "Q41", **evidence},
        )

    def _merge(self, target=None):
        return self.api_client.post(
            reverse("genre-merge-overview", kwargs={"pk": self.source.uuid}),
            {"target": str((target or self.target).uuid)},
            format="json",
        )

    def _preview(self):
        return self.api_client.get(
            reverse("genre-merge-overview-preview", kwargs={"pk": self.source.uuid}),
            {"target": str(self.target.uuid)},
        )

    def _rule(self, list_name, **row):
        provenance = {"decisionId": f"test-{list_name}", "source": "test", "rationale": "test"}
        if list_name in {"essential_songs", "genre_alias", "synthetic_overview_resolutions"}:
            provenance = None
        upsert_admin_rule(list_name, row, self.admin, provenance=provenance)

    def _revision(self):
        return GenreGraphDataset.objects.get(pk=DATASET_KEY).revision

    def _assert_refused(self, message):
        before = self._revision()

        response = self._merge()

        assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content
        assert message in response.content.decode()
        assert self._revision() == before
        assert not CurationEntry.objects.filter(list_name="genre_merges", key__startswith=LOCAL).exists()

    def test_merge_overview_into_candidate_then_everything_moved(self):
        self._install()
        self._alert(candidateItemIds=[TARGET, OTHER])
        self._rule("essential_songs", item_id=LOCAL, musicbrainz_recording_id=MB_ID, position="1")
        self._rule("genre_alias", musicbrainz_genre_name="greek", wikidata_genre_name="x", target_item_id=LOCAL)
        self._rule("song_genre", musicbrainz_recording_id=MB_ID, genre_item_id=LOCAL)

        response = self._merge()

        assert response.status_code == status.HTTP_200_OK, response.content
        self.target.refresh_from_db()
        assert list(
            GenreClassificationParent.objects.filter(child_id=self.child.pk).values_list("parent_id", flat=True)
        ) == [self.target.pk]
        assert song_genre(self.song) == self.target
        assert list(self.target.essential_songs.all()) == [self.song]
        assert not self.source.essential_songs.exists()
        alias = CurationEntry.objects.get(list_name="genre_alias", key="greek")
        assert alias.values["target_item_id"] == TARGET
        assert CurationEntry.objects.get(list_name="song_genre").values["genre_item_id"] == TARGET
        rule = CurationEntry.objects.get(list_name="genre_merges", key=f"{LOCAL}\t{TARGET}")
        assert rule.values["decision_id"].startswith("overview-merge-")
        actors = HistoryEntry.objects.filter(content_uuid__in=[rule.uuid, alias.uuid]).values_list(
            "actor_id", flat=True
        )
        assert set(actors) == {self.admin.pk}
        assert not CurationReviewItem.objects.filter(
            reason=CurationReviewItem.Reason.SYNTHETIC_OVERVIEW_SUPERSEDED
        ).exists()

    def test_merge_overview_essential_songs_set_by_admin_then_appended_to_the_targets(self):
        self._install()
        self._alert(candidateItemIds=[TARGET])
        mbids = [f"{digit * 8}-{digit * 4}-4{digit * 3}-8{digit * 3}-{digit * 12}" for digit in "765"]
        first, second, third = (
            self.model_fixture_factory.create_song(f"Song {mbid}", None, musicbrainz_recording_id=mbid)
            for mbid in mbids
        )
        for genre, songs in ((self.source, [second, third]), (self.target, [first])):
            response = self.api_client.put(
                reverse("genre-detail", kwargs={"pk": genre.uuid}),
                {"essentialSongs": [str(song.uuid) for song in songs]},
                format="json",
            )
            assert response.status_code == status.HTTP_200_OK, response.content

        response = self._merge()

        assert response.status_code == status.HTTP_200_OK, response.content
        songs = self.target.essential_songs.order_by("genreessentialsong__position")
        assert list(songs) == [first, second, third]
        assert not self.source.essential_songs.exists()
        entries = CurationEntry.objects.filter(list_name="essential_songs")
        assert [e.key for e in sorted(entries, key=lambda e: int(e.values["position"]))] == [
            f"{TARGET}\t{mbid}" for mbid in mbids
        ]

    def test_merge_overview_into_non_candidate_then_400_and_no_write(self):
        self._install()
        self._alert(candidateItemIds=[OTHER])

        self._assert_refused(OTHER)

    def test_merge_overview_without_alert_then_400_and_no_write(self):
        self._install()

        self._assert_refused("no open proposal")

    def test_merge_overview_alert_without_candidates_then_400_and_no_write(self):
        self._install()
        self._alert()

        self._assert_refused("run a full pipeline run")

    def test_merge_overview_blocking_row_then_400_names_it(self):
        self._install()
        self._alert(candidateItemIds=[TARGET])
        self._rule("synthetic_overview_resolutions", item_id=LOCAL, action="remove", replacement_item_id="")

        preview = self._preview()

        assert preview.status_code == status.HTTP_200_OK, preview.content
        assert [row["list_name"] for row in preview.data["blocking_rows"]] == ["synthetic_overview_resolutions"]
        self._assert_refused("synthetic_overview_resolutions")

    def test_merge_overview_chain_into_source_then_accepted(self):
        self._install()
        self._alert(candidateItemIds=[TARGET])
        # Hand writes refuse such a row while LOCAL is not itself merged, so it is stored directly.
        CurationEntry.objects.create(
            actor=None,
            list_name="genre_merges",
            key=f"Q2\t{LOCAL}",
            values={"operation": "merge", "decision_id": "old", "decision_source": "test"},
        )

        response = self._merge()

        assert response.status_code == status.HTTP_200_OK, response.content

    def test_merge_overview_target_retired_while_waiting_then_400(self):
        self._install()
        self._alert(candidateItemIds=[TARGET])
        stale_target = Genre.objects.select_related("graph_node").get(pk=self.target.pk)
        assert stale_target.graph_node.is_active
        type(stale_target.graph_node).objects.filter(pk=stale_target.graph_node.pk).update(is_active=False)

        with self.assertRaises(AppValidationException):
            Genre.objects.merge_overview_instance(self.source, stale_target, self.admin)

    def test_merge_overview_preview_counts(self):
        self._install()
        self._alert(candidateItemIds=[TARGET])
        self._rule("song_genre", musicbrainz_recording_id=MB_ID, genre_item_id=LOCAL)

        response = self._preview()

        assert response.status_code == status.HTTP_200_OK, response.content
        assert response.data == {
            "songs": 1,
            "essential_songs": 1,
            "children": 1,
            "moved_rows": [{"list_name": "song_genre", "count": 1}],
            "blocking_rows": [],
        }
        assert not CurationEntry.objects.filter(list_name="genre_merges").exists()

    def test_merge_overview_then_lexicon_serves_target_under_both_ids(self):
        self._install()
        self._alert(candidateItemIds=[TARGET])
        _snapshot(json.dumps(_index([_region("Q41", genres=[], overviewItemId=LOCAL)])).encode())
        assert self._merge().status_code == status.HTTP_200_OK

        response = self.api_client.get(reverse("region-map-genres"))

        assert [(row["itemId"], row["uuid"]) for row in response.json()] == [
            (LOCAL, str(self.target.uuid)),
            (TARGET, str(self.target.uuid)),
        ]

    def test_merge_overview_then_memoised_place_graph_names_target(self):
        self._install()
        self._alert(candidateItemIds=[TARGET])
        region = _region("Q41", genres=[], overviewItemId=LOCAL)
        _snapshot(json.dumps(_index([region])).encode())
        assert load_place_graph().overviews["Q41"] == LOCAL

        assert self._merge().status_code == status.HTTP_200_OK

        assert load_place_graph().overviews["Q41"] == TARGET

    def test_genre_merges_written_by_hand_then_generated_source_refused(self):
        url = reverse("curation-entries", kwargs={"list_name": "genre_merges"})
        row = {
            "source_item_id": LOCAL,
            "target_item_id": TARGET,
            "operation": "merge",
            "decision_id": "d1",
            "decision_source": "test",
            "reason": "test",
        }

        refused = self.api_client.post(url, {"row": row}, format="json")
        accepted = self.api_client.post(url, {"row": {**row, "source_item_id": "Q1"}}, format="json")
        patched = self.api_client.patch(
            reverse("curation-entry", kwargs={"list_name": "genre_merges", "uuid": accepted.data["uuid"]}),
            {"row": {"source_item_id": LOCAL}},
            format="json",
        )

        assert refused.status_code == status.HTTP_400_BAD_REQUEST, refused.content
        assert accepted.status_code == status.HTTP_201_CREATED, accepted.content
        assert patched.status_code == status.HTTP_400_BAD_REQUEST, patched.content

    def test_synthetic_overview_removal_then_needs_an_orphaned_alert(self):
        url = reverse("curation-entries", kwargs={"list_name": "synthetic_overview_resolutions"})
        row = {"item_id": LOCAL, "action": "remove", "replacement_item_id": "", "reason": "gone"}

        refused = self.api_client.post(url, {"row": row}, format="json")
        CurationReviewItem.objects.create(
            column="item_id",
            item_id=LOCAL,
            reason=CurationReviewItem.Reason.SYNTHETIC_OVERVIEW_ORPHANED,
            evidence={"regionId": None},
        )
        accepted = self.api_client.post(url, {"row": row}, format="json")
        CurationReviewItem.objects.all().delete()
        patched = self.api_client.patch(
            reverse(
                "curation-entry", kwargs={"list_name": "synthetic_overview_resolutions", "uuid": accepted.data["uuid"]}
            ),
            {"row": {"reason": "still gone"}},
            format="json",
        )

        assert refused.status_code == status.HTTP_400_BAD_REQUEST, refused.content
        assert accepted.status_code == status.HTTP_201_CREATED, accepted.content
        assert patched.status_code == status.HTTP_200_OK, patched.content
