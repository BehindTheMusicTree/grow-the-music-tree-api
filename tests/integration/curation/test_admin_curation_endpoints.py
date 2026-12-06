import uuid as uuid_lib
from datetime import UTC, datetime
from unittest.mock import patch

from django.urls import reverse
from rest_framework import status

from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.lineage_rel.CriteriaLineageRel import CriteriaLineageRel
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from grow.model.song.Song import Song
from grow.youtube import YoutubeLookupError
from tests.integration.permission.test_google_id_token_auth import VERIFY, VIEWER_CLAIMS
from tests.utils.AppTestCase import AppTestCase
from tests.utils.curation_export import declare_local_addition, record_export
from tests.utils.essential_songs import add_essential_song
from tests.utils.openapi import assert_response_matches_schema
from tests.utils.song_graph import install_song_graph

FETCH = "grow.model.song.SongCurationManager.fetch_video_metadata"
MB_ID = "11111111-1111-4111-8111-111111111111"


class TestCase(AppTestCase):
    def _rock(self) -> Genre:
        return self.model_fixture_factory.create_genre("Rock", wikidata_id="Q11399")

    def _rule(self, list_name: str) -> list[dict]:
        return [
            {**entry.values, "key": entry.key} for entry in CurationEntry.objects.filter(list_name=list_name, user=None)
        ]

    def _song(self, title="Song", genre=None, mb_id=MB_ID) -> Song:
        return self.model_fixture_factory.create_song(title, genre, musicbrainz_recording_id=mb_id)

    def _assign(self, songs, genre):
        return self.api_client.post(
            path=reverse("song-assign-genre"),
            data={"songs": [str(r.uuid) for r in songs], "genre": str(genre.uuid) if genre else None},
            format="json",
        )

    def _forbidden_and_unauthorized(self, method: str, path: str, data=None):
        call = getattr(self.api_client, method)
        self.api_client.credentials()
        assert call(path=path, data=data, format="json").status_code == status.HTTP_401_UNAUTHORIZED
        self.api_client.credentials(HTTP_AUTHORIZATION="Bearer some-token")
        with patch(VERIFY, return_value=VIEWER_CLAIMS):
            assert call(path=path, data=data, format="json").status_code == status.HTTP_403_FORBIDDEN

    def _undo(self, response):
        return self.api_client.post(
            path=reverse("song-undo-assign-genre"), data={"undoToken": response.json()["undoToken"]}, format="json"
        )

    def test_assign_genre_then_rule_row_and_undo(self):
        rock = self._rock()
        song = self._song()
        install_song_graph({rock: []})

        response = self._assign([song], rock)

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["previous"] == [{"uuid": str(song.uuid), "genre": None}]
        song.refresh_from_db()
        assert song.membership_genre.pk == rock.pk
        assert song.is_manually_edited
        [rule] = self._rule("song_genre")
        assert rule["genre_item_id"] == "Q11399"
        assert rule["key"] == MB_ID

        undo = self._undo(response)

        assert undo.status_code == status.HTTP_204_NO_CONTENT
        song.refresh_from_db()
        assert song.membership_genre is None
        assert not song.is_manually_edited
        assert self._rule("song_genre") == []

    def test_assign_then_unlink_then_rule_carries_admin_provenance(self):
        rock = self._rock()
        song = self._song()
        install_song_graph({rock: []})

        self._assign([song], rock)
        assigned = CurationEntry.objects.get(list_name="song_genre", key=MB_ID, user=None)
        self._assign([song], None)
        unlinked = CurationEntry.objects.get(list_name="song_genre", key=MB_ID, user=None)

        for entry in (assigned, unlinked):
            assert entry.values["decision_id"].startswith("admin-")
            assert entry.values["decision_source"] == "admin curation"
            assert entry.reason.startswith("grow admin edit by ")
        assert assigned.values["decision_id"] != unlinked.values["decision_id"]
        assert unlinked.values["genre_item_id"] == ""

    def test_undo_restores_previous_rule_row(self):
        rock, jazz = self._rock(), self.model_fixture_factory.create_genre("Jazz", wikidata_id="Q8341")
        song = self._song()
        install_song_graph({rock: [], jazz: []})
        self._assign([song], rock)

        undo = self._undo(self._assign([song], jazz))

        assert undo.status_code == status.HTTP_204_NO_CONTENT
        song.refresh_from_db()
        assert song.membership_genre.pk == rock.pk
        [rule] = self._rule("song_genre")
        assert rule["genre_item_id"] == "Q11399"

    def test_assign_genre_batch_then_undo_restores_each(self):
        rock, jazz = self._rock(), self.model_fixture_factory.create_genre("Jazz", wikidata_id="Q8341")
        a = self._song("A", rock)
        b = self._song("B", None, "22222222-2222-4222-8222-222222222222")

        install_song_graph({rock: [a], jazz: []})
        response = self._assign([a, b], jazz)

        assert response.json()["previous"] == [
            {"uuid": str(a.uuid), "genre": str(rock.uuid)},
            {"uuid": str(b.uuid), "genre": None},
        ]
        assert self._undo(response).status_code == status.HTTP_204_NO_CONTENT
        a.refresh_from_db()
        b.refresh_from_db()
        assert a.membership_genre.pk == rock.pk
        assert b.membership_genre is None

    def test_undo_from_genre_without_wikidata_id_restores_it(self):
        local = self.model_fixture_factory.create_genre("Local")
        song = self._song("A", local)

        rock = self._rock()
        install_song_graph({local: [song], rock: []})
        response = self._assign([song], rock)

        assert response.json()["previous"] == [{"uuid": str(song.uuid), "genre": str(local.uuid)}]
        assert self._undo(response).status_code == status.HTTP_204_NO_CONTENT
        song.refresh_from_db()
        assert song.membership_genre.pk == local.pk

    def test_undo_when_song_changed_since_then_409_and_nothing_restored(self):
        rock, jazz = self._rock(), self.model_fixture_factory.create_genre("Jazz", wikidata_id="Q8341")
        song = self._song()
        install_song_graph({rock: [], jazz: []})
        first = self._assign([song], rock)
        self._assign([song], jazz)

        undo = self._undo(first)

        assert undo.status_code == status.HTTP_409_CONFLICT
        song.refresh_from_db()
        assert song.membership_genre.pk == jazz.pk

    def test_undo_token_is_single_use_and_unknown_token_is_404(self):
        song = self._song()
        rock = self._rock()
        install_song_graph({rock: []})
        response = self._assign([song], rock)

        assert self._undo(response).status_code == status.HTTP_204_NO_CONTENT
        assert self._undo(response).status_code == status.HTTP_404_NOT_FOUND

    def test_undo_then_401_and_403(self):
        self._forbidden_and_unauthorized(
            "post", reverse("song-undo-assign-genre"), {"undoToken": str(uuid_lib.uuid4())}
        )

    def test_assign_genre_without_musicbrainz_id_then_400_and_nothing_written(self):
        rock = self._rock()
        ok, bad = self._song(), self._song("Bad", None, None)

        install_song_graph({rock: []})
        response = self._assign([ok, bad], rock)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not CurationEntry.objects.filter(list_name="song_genre").exists()
        ok.refresh_from_db()
        assert ok.membership_genre is None

    def test_assign_genre_then_401_and_403(self):
        self._forbidden_and_unauthorized("post", reverse("song-assign-genre"), {"songs": [], "genre": None})

    def test_patch_video_then_rule_row_and_youtube_called(self):
        song = self._song(genre=self._rock())
        song.youtube_view_count = 99
        song.save()
        old_video_id = song.youtube_video_id

        with patch(FETCH, return_value=("not_embeddable", {"mode": "allowed", "countries": ["FR"]})) as fetch:
            response = self.api_client.patch(
                reverse("song-detail", kwargs={"pk": song.uuid}), {"youtubeVideoId": "abc"}, format="json"
            )

        assert response.status_code == status.HTTP_200_OK
        fetch.assert_called_once_with("abc")
        song.refresh_from_db()
        assert (song.youtube_video_id, song.youtube_unplayable_reason) == ("abc", "not_embeddable")
        assert song.youtube_view_count is None
        assert song.is_manually_edited
        entry = HistoryEntry.objects.get(action=HistoryAction.UPDATED)
        assert (entry.actor, entry.old_value, entry.new_value) == (self.admin, old_video_id, "abc")
        [rule] = self._rule("recording_youtube_video")
        assert rule["youtube_video_id"] == "abc"
        assert rule["unplayable_reason"] == ""

    def test_patch_explicit_reason_preserves_reason_and_fetches_policy(self):
        song = self._song(genre=self._rock())

        with patch(FETCH, return_value=(None, {"mode": "allowed", "countries": ["FR"]})) as fetch:
            response = self.api_client.patch(
                reverse("song-detail", kwargs={"pk": song.uuid}),
                {"youtubeVideoId": "abc", "youtubeUnplayableReason": "private"},
                format="json",
            )

        assert response.status_code == status.HTTP_200_OK
        fetch.assert_called_once_with("abc")
        song.refresh_from_db()
        assert song.youtube_unplayable_reason == "private"
        assert self._rule("recording_youtube_video")[0]["unplayable_reason"] == "private"

    def test_patch_same_video_then_unplayable_reason_kept(self):
        song = self._song(genre=self._rock())
        Song.objects.filter(pk=song.pk).update(youtube_video_id="abc", youtube_unplayable_reason="not_embeddable")

        with patch(FETCH) as fetch:
            response = self.api_client.patch(
                reverse("song-detail", kwargs={"pk": song.uuid}), {"youtubeVideoId": "abc"}, format="json"
            )

        assert response.status_code == status.HTTP_200_OK
        fetch.assert_not_called()
        song.refresh_from_db()
        assert song.youtube_unplayable_reason == "not_embeddable"

    def test_patch_video_null_then_cleared_without_lookup(self):
        song = self._song(genre=self._rock())

        with patch(FETCH) as fetch:
            response = self.api_client.patch(
                reverse("song-detail", kwargs={"pk": song.uuid}), {"youtubeVideoId": None}, format="json"
            )

        assert response.status_code == status.HTTP_200_OK
        fetch.assert_not_called()
        song.refresh_from_db()
        assert song.youtube_video_id is None

    def test_patch_when_youtube_down_then_502_and_nothing_written(self):
        song = self._song(genre=self._rock())

        with patch(FETCH, side_effect=YoutubeLookupError("down")):
            response = self.api_client.patch(
                reverse("song-detail", kwargs={"pk": song.uuid}), {"youtubeVideoId": "abc"}, format="json"
            )

        assert response.status_code == status.HTTP_502_BAD_GATEWAY
        assert not CurationEntry.objects.filter(list_name="recording_youtube_video").exists()

    def test_patch_other_field_or_no_musicbrainz_id_then_400(self):
        song = self._song(genre=self._rock())
        bare = self._song("Bare", None, None)
        url = reverse("song-detail", kwargs={"pk": song.uuid})

        assert self.api_client.patch(url, {"title": "x"}, format="json").status_code == status.HTTP_400_BAD_REQUEST
        assert (
            self.api_client.patch(url, {"youtubeVideoId": "abc", "title": "x"}, format="json").status_code
            == status.HTTP_400_BAD_REQUEST
        )
        with patch(FETCH, return_value=None):
            response = self.api_client.patch(
                reverse("song-detail", kwargs={"pk": bare.uuid}), {"youtubeVideoId": "abc"}, format="json"
            )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_patch_then_401_and_403_and_put_still_405(self):
        song = self._song(genre=self._rock())
        url = reverse("song-detail", kwargs={"pk": song.uuid})
        self._forbidden_and_unauthorized("patch", url, {"youtubeVideoId": "abc"})
        self.api_client.credentials()
        assert self.api_client.put(url, {"title": "x"}, format="json").status_code in (
            status.HTTP_401_UNAUTHORIZED,
            status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    def test_link_suggestions_then_sorted_by_shared_artists(self):
        rock = self._rock()
        a1, a2 = self.model_fixture_factory.create_artist("A1"), self.model_fixture_factory.create_artist("A2")
        known = self._song("Known", rock)
        known.artists.add(a1, a2)
        one = self._song("One", None, "44444444-4444-4444-8444-444444444444")
        one.artists.add(a1)
        two = self._song("Two", None, "55555555-5555-4555-8555-555555555555")
        two.artists.add(a1, a2)
        stranger = self._song("Stranger", None, "66666666-6666-4666-8666-666666666666")
        stranger.artists.add(self.model_fixture_factory.create_artist("Other"))

        response = self.api_client.get(reverse("genre-link-suggestions", kwargs={"pk": rock.uuid}))

        assert response.status_code == status.HTTP_200_OK
        assert [(r["uuid"], r["sharedArtists"]) for r in response.json()] == [(str(two.uuid), 2), (str(one.uuid), 1)]

    def test_link_suggestions_then_401_and_403(self):
        self._forbidden_and_unauthorized("get", reverse("genre-link-suggestions", kwargs={"pk": uuid_lib.uuid4()}))

    def test_link_suggestions_then_read_graph_subtree_not_legacy_lineage(self):
        overview = self.model_fixture_factory.create_genre("Overview", tree_name="regional")
        style = self.model_fixture_factory.create_genre("Style", tree_name="regional")
        # Display parent elsewhere, the overview is only a graph parent.
        child = self.model_fixture_factory.create_genre("Child", parent=style, tree_name="regional")
        legacy_child = self.model_fixture_factory.create_genre("Legacy child", tree_name="regional")
        graph_artist = self.model_fixture_factory.create_artist("Graph artist")
        legacy_artist = self.model_fixture_factory.create_artist("Legacy artist")
        known = self._song("Known", child)
        known.artists.add(graph_artist)
        legacy_known = self._song("Legacy known", legacy_child, "77777777-7777-4777-8777-777777777777")
        legacy_known.artists.add(legacy_artist)
        install_song_graph(
            {overview: [], style: [], child: [known], legacy_child: [legacy_known]},
            classifications=[(child, style), (child, overview)],
        )
        CriteriaLineageRel.objects.create(user=None, descendant=legacy_child, ascendant=overview, degree=1)
        suggested = self._song("Suggested", None, "44444444-4444-4444-8444-444444444444")
        suggested.artists.add(graph_artist)
        self._song("Legacy suggested", None, "55555555-5555-4555-8555-555555555555").artists.add(legacy_artist)

        response = self.api_client.get(reverse("genre-link-suggestions", kwargs={"pk": overview.uuid}))

        assert response.status_code == status.HTTP_200_OK
        assert [r["uuid"] for r in response.json()] == [str(suggested.uuid)]

    def _secondary(self, method: str, genre: Genre, parent: Genre):
        url = reverse("genre-secondary-parent", kwargs={"pk": genre.uuid, "parent_uuid": parent.uuid})
        return getattr(self.api_client, method)(url)

    def test_secondary_parent_between_global_genres_then_400_and_prohibit_recorded(self):
        root = self.model_fixture_factory.create_genre("Music", wikidata_id="Q638")
        genre = self.model_fixture_factory.create_genre("Grunge", wikidata_id="Q11366", parent=root)
        other = self.model_fixture_factory.create_genre("Punk", wikidata_id="Q3071", parent=root)

        response = self._secondary("post", genre, other)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not genre.secondary_parents.exists()
        assert not GenreEdgeRule.objects.filter(item_id="Q11366", target_item_id="Q3071").exists()

        undo = self._secondary("delete", genre, other)

        assert undo.status_code == status.HTTP_200_OK
        [rule] = GenreEdgeRule.objects.filter(item_id="Q11366", target_item_id="Q3071")
        assert (rule.relation, rule.action) == ("classification", "prohibit")

    def test_secondary_parent_invalid_then_400(self):
        root = self.model_fixture_factory.create_genre("Music", wikidata_id="Q638")
        genre = self.model_fixture_factory.create_genre("Grunge", wikidata_id="Q11366", parent=root)
        local = self.model_fixture_factory.create_genre("Local")

        assert self._secondary("post", genre, genre).status_code == status.HTTP_400_BAD_REQUEST
        assert self._secondary("post", genre, root).status_code == status.HTTP_400_BAD_REQUEST
        assert self._secondary("post", genre, local).status_code == status.HTTP_400_BAD_REQUEST
        assert not CurationEntry.objects.filter(list_name="secondary_parents").exists()

    def test_secondary_parent_then_401_and_403(self):
        url = reverse("genre-secondary-parent", kwargs={"pk": uuid_lib.uuid4(), "parent_uuid": uuid_lib.uuid4()})
        self._forbidden_and_unauthorized("post", url)
        self._forbidden_and_unauthorized("delete", url)

    def test_alias_of_then_rule_and_everything_moved(self):
        root = self.model_fixture_factory.create_genre("Music", wikidata_id="Q638")
        target = self.model_fixture_factory.create_genre("Alternative rock", wikidata_id="Q11366", parent=root)
        source = self.model_fixture_factory.create_genre("alt rock", parent=root)
        child = self.model_fixture_factory.create_genre("Child", parent=source)
        song = self._song("Song", source)
        # A graph revision needs the tree-version and curation-export singletons a real tree import leaves.
        GenreTreeVersion.objects.get_or_create(
            pk=1, defaults={"token": uuid_lib.uuid4(), "closure_token": uuid_lib.uuid4()}
        )
        record_export(datetime(2026, 11, 14, tzinfo=UTC), ["Q638"])
        declare_local_addition(source)
        install_song_graph(
            {root: [], target: [], source: [song], child: []},
            classifications=[(target, root), (source, root), (child, source)],
            node_overrides={
                target: {"displayParentId": "Q638"},
                source: {"displayParentId": "Q638"},
                child: {"displayParentId": f"LOCAL:{source.pk}"},
            },
            use_wikidata_ids=True,
        )
        add_essential_song(source, song)
        url = reverse("genre-alias-of", kwargs={"pk": source.uuid})

        preview = self.api_client.get(
            reverse("genre-alias-of-preview", kwargs={"pk": source.uuid}), {"target": str(target.uuid)}
        )
        response = self.api_client.post(url, {"target": str(target.uuid)}, format="json")

        assert preview.json() == {"songs": 1, "essentialSongs": 1, "children": 1}
        assert response.status_code == status.HTTP_200_OK, response.json()
        source.refresh_from_db()
        assert not source.graph_node.is_active
        song.refresh_from_db()
        child.refresh_from_db()
        assert song.membership_genre.pk == target.pk
        assert child.parent.pk == target.pk
        assert list(target.essential_songs.all()) == [Song.objects.get(pk=song.pk)]
        [rule] = self._rule("genre_alias")
        assert (rule["key"], rule["wikidata_genre_name"], rule["target_item_id"]) == (
            "alt rock",
            "Alternative rock",
            "Q11366",
        )
        assert [r["key"] for r in self._rule("essential_songs")] == [f"Q11366\t{MB_ID}"]

    def test_alias_of_descendant_then_400(self):
        root = self.model_fixture_factory.create_genre("Music", wikidata_id="Q638")
        source = self.model_fixture_factory.create_genre("alt rock", parent=root)
        descendant = self.model_fixture_factory.create_genre("Sub", wikidata_id="Q1", parent=source)

        response = self.api_client.post(
            reverse("genre-alias-of", kwargs={"pk": source.uuid}), {"target": str(descendant.uuid)}, format="json"
        )
        preview = self.api_client.get(
            reverse("genre-alias-of-preview", kwargs={"pk": source.uuid}), {"target": str(descendant.uuid)}
        )

        assert response.status_code == preview.status_code == status.HTTP_400_BAD_REQUEST
        assert Genre.objects.filter(pk=source.pk).exists()
        assert not CurationEntry.objects.filter(list_name="genre_alias").exists()

    def test_alias_of_graph_only_descendant_then_400(self):
        root = self.model_fixture_factory.create_genre("Music", wikidata_id="Q638")
        source = self.model_fixture_factory.create_genre("alt rock", parent=root)
        descendant = self.model_fixture_factory.create_genre("Sub", wikidata_id="Q1", parent=root)
        install_song_graph(
            {root: [], source: [], descendant: []}, classifications=[(descendant, root), (descendant, source)]
        )
        CriteriaLineageRel.objects.filter(descendant=descendant, ascendant=source).delete()

        response = self.api_client.get(
            reverse("genre-alias-of-preview", kwargs={"pk": source.uuid}), {"target": str(descendant.uuid)}
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_alias_of_not_allowed_then_400(self):
        wikidata = self.model_fixture_factory.create_genre("Rock", wikidata_id="Q11399")
        other = self.model_fixture_factory.create_genre("Jazz", wikidata_id="Q8341")
        local_a = self.model_fixture_factory.create_genre("Local A")
        local_b = self.model_fixture_factory.create_genre("Local B")

        for source, target in ((wikidata, other), (local_a, local_b)):
            url = reverse("genre-alias-of", kwargs={"pk": source.uuid})
            response = self.api_client.post(url, {"target": str(target.uuid)}, format="json")
            preview = self.api_client.get(
                reverse("genre-alias-of-preview", kwargs={"pk": source.uuid}), {"target": str(target.uuid)}
            )
            assert response.status_code == status.HTTP_400_BAD_REQUEST
            assert preview.status_code == status.HTTP_400_BAD_REQUEST
        assert not CurationEntry.objects.filter(list_name="genre_alias").exists()
        assert Genre.objects.filter(pk=wikidata.pk).exists()

    def test_alias_of_then_401_and_403(self):
        pk = uuid_lib.uuid4()
        self._forbidden_and_unauthorized("post", reverse("genre-alias-of", kwargs={"pk": pk}), {"target": str(pk)})
        self._forbidden_and_unauthorized("get", reverse("genre-alias-of-preview", kwargs={"pk": pk}))

    def test_put_reorder_essential_songs_then_output_reordered_and_same_put_writes_nothing(self):
        genre = self._rock()
        a = self._song("A", genre)
        b = self._song("B", genre, "77777777-7777-4777-8777-777777777777")
        url = reverse("genre-detail", kwargs={"pk": genre.uuid})

        self.api_client.put(url, {"essentialSongs": [str(a.uuid), str(b.uuid)]}, format="json")
        response = self.api_client.put(url, {"essentialSongs": [str(b.uuid), str(a.uuid)]}, format="json")

        assert response.status_code == status.HTTP_200_OK
        payload = assert_response_matches_schema(response, "/v1/genres/{uuid}/", method="put")
        assert payload["uuid"] == str(genre.uuid)
        assert [s["uuid"] for s in payload["essentialSongs"]] == [str(b.uuid), str(a.uuid)]
        history = HistoryEntry.objects.count()
        self.api_client.put(url, {"essentialSongs": [str(b.uuid), str(a.uuid)]}, format="json")
        assert HistoryEntry.objects.count() == history

    def test_patch_genre_is_not_allowed(self):
        genre = self._rock()
        url = reverse("genre-detail", kwargs={"pk": genre.uuid})

        response = self.api_client.patch(url, {"summary": "Updated summary"}, format="json")

        assert response.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
        assert "PUT" in response.headers["Allow"]
        assert "PATCH" not in response.headers["Allow"]

    def test_put_summary_and_essential_songs_then_rules(self):
        genre = self._rock()
        a = self._song("A", genre)
        b = self._song("B", genre, "77777777-7777-4777-8777-777777777777")
        url = reverse("genre-detail", kwargs={"pk": genre.uuid})

        response = self.api_client.put(
            url, {"summary": "Loud.", "essentialSongs": [str(b.uuid), str(a.uuid)]}, format="json"
        )

        assert response.status_code == status.HTTP_200_OK
        genre.refresh_from_db()
        assert genre.summary == "Loud."
        assert genre.is_manually_edited
        assert {t.pk for t in genre.essential_songs.all()} == {a.pk, b.pk}
        [summary] = self._rule("summary_overrides")
        assert summary["summary"] == "Loud."
        positions = {r["key"].split("\t")[1]: r["position"] for r in self._rule("essential_songs")}
        assert positions == {str(b.musicbrainz_recording_id): "1", str(a.musicbrainz_recording_id): "2"}

        self.api_client.put(url, {"essentialSongs": [str(a.uuid)]}, format="json")

        assert [r["key"].split("\t")[1] for r in self._rule("essential_songs")] == [str(a.musicbrainz_recording_id)]

    def test_put_blank_summary_then_override_row_with_empty_summary_and_locked(self):
        genre = self._rock()
        genre.summary = "Loud."
        genre.summary_source_url = "https://en.wikipedia.org/wiki/Rock_music"
        genre.save(update_fields=["summary", "summary_source_url"])

        response = self.api_client.put(
            reverse("genre-detail", kwargs={"pk": genre.uuid}), {"summary": ""}, format="json"
        )

        assert response.status_code == status.HTTP_200_OK
        genre.refresh_from_db()
        assert genre.summary == ""
        assert genre.summary_source_url is None
        assert genre.is_manually_edited
        [summary] = self._rule("summary_overrides")
        assert summary["summary"] == ""

    def test_put_unchanged_then_no_rule_and_no_lock(self):
        genre = self._rock()
        a = self._song("A", genre)
        add_essential_song(genre, a)
        genre.summary = "Loud."
        genre.save(update_fields=["summary"])

        response = self.api_client.put(
            reverse("genre-detail", kwargs={"pk": genre.uuid}),
            {"summary": "Loud.", "essentialSongs": [str(a.uuid)]},
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK
        genre.refresh_from_db()
        assert not genre.is_manually_edited
        assert not CurationEntry.objects.filter(list_name__in=["summary_overrides", "essential_songs"]).exists()

    def test_put_essential_track_without_musicbrainz_id_then_400(self):
        genre = self._rock()
        bare = self._song("Bare", genre, None)

        response = self.api_client.put(
            reverse("genre-detail", kwargs={"pk": genre.uuid}), {"essentialSongs": [str(bare.uuid)]}, format="json"
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not genre.essential_songs.exists()
