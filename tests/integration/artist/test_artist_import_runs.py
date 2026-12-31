import gzip
import io
import json
import resource
import sys
import uuid
from datetime import timedelta
from unittest import mock
from unittest.mock import ANY

import pytest
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from grow.artist.bulk_import.ArtistImportStaging import ArtistImportStaging
from grow.artist_selection_counts.projection import rebuild as rebuild_artist_selection_counts
from grow.artist_selection_counts.verification import check as check_artist_selection_counts
from grow.artist_song.rebuild import rebuild_artist_song
from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.bulk_import.copy_part import FlushingWriter
from grow.bulk_import.staging_partitions import purge_orphan_staging
from grow.model.album.Album import Album
from grow.model.artist.Artist import Artist
from grow.model.artist_alias.ArtistAlias import ArtistAlias
from grow.model.artist_link.ArtistLink import ArtistLink
from grow.model.artist_membership.ArtistMembership import ArtistMembership
from grow.model.artist_place.ArtistPlace import ArtistPlace
from grow.model.artist_song.ArtistSong import ArtistSong
from grow.model.import_run.ImportRun import ImportRun
from grow.model.song_search.SongSearch import SongSearch
from grow.model.song_search.SongSearchState import SongSearchState
from grow.song_search.rebuild import rebuild_song_search
from tests.utils.AppTestCase import AppTestCase
from tests.utils.staging import ensure_staging_partitions

BAND = "83d91898-7763-47d7-b03b-b92132375c47"
MEMBER = "e8ff7d2c-9c55-4e2d-8a5e-0e2f1e0d1c11"
RELEASE_GROUP = "f5093c06-23e3-404f-aeaa-40f72885ee3a"
ARTIST = {
    "musicbrainz_artist_id": BAND,
    "name": "Pink Floyd",
    "type": "group",
    "country": "GB",
    "begin_year": 1965,
    "end_year": 2014,
    "ended": True,
    "members": [
        {"musicbrainz_artist_id": MEMBER, "begin_year": 1965, "end_year": 1985, "ended": True, "roles": ["bass guitar"]}
    ],
    "links": [{"kind": "official", "url": "https://www.pinkfloyd.com/"}],
    "release_groups": [
        {
            "musicbrainz_release_group_id": RELEASE_GROUP,
            "title": "The Wall",
            "primary_type": "Album",
            "secondary_types": [],
            "first_release_year": 1979,
        }
    ],
}
PERSON = {
    **ARTIST,
    "musicbrainz_artist_id": MEMBER,
    "name": "Roger Waters",
    "type": "person",
    "end_year": None,
    "ended": False,
    "members": [],
    "links": [],
}
IMAGE = {
    "url": "https://upload.wikimedia.org/wikipedia/commons/thumb/d/d4/Pink_Floyd_-_all_members.jpg/500px-Pink_Floyd_-_all_members.jpg",
    "page_url": "https://commons.wikimedia.org/wiki/File:Pink_Floyd_-_all_members.jpg",
    "author": "Storm Thorgerson",
    "license": "CC BY-SA 4.0",
    "license_url": "https://creativecommons.org/licenses/by-sa/4.0",
}
ORIGIN = {
    "name": "Liverpool",
    "musicbrainz_area_id": "7a1b1b43-2d8e-4e0a-8b8a-5b3a3e0f6c11",
    "kind": "city",
    "source": "begin_area",
    "wikidata_id": "Q24826",
    "longitude": -2.99,
    "latitude": 53.41,
    "region_id": "Q23",
}
BORN_IN = {
    "relationship": "birth",
    "source": "musicbrainz",
    "name": "Liverpool",
    "musicbrainz_area_id": "7a1b1b43-2d8e-4e0a-8b8a-5b3a3e0f6c11",
    "kind": "city",
    "wikidata_id": "Q24826",
    "longitude": -2.99,
    "latitude": 53.41,
    "region_id": "Q23",
}
WORKED_IN = {
    "relationship": "work",
    "source": "wikidata",
    "name": None,
    "musicbrainz_area_id": None,
    "kind": None,
    "wikidata_id": "Q84",
    "longitude": None,
    "latitude": None,
    "region_id": None,
}
FORMED_IN = {**BORN_IN, "relationship": "formation"}
ORIGIN_COLUMNS = (
    "origin_name",
    "origin_kind",
    "origin_source",
    "origin_wikidata_id",
    "origin_longitude",
    "origin_latitude",
    "origin_region_id",
)
OTHER = "0c4b2a83-6a5c-4c1d-9f43-3b9d8f0b2e11"
RUNS = reverse("artist-list") + "import-runs/"


def _gzip_ndjson(artists: list[dict]) -> bytes:
    return gzip.compress("".join(json.dumps(artist) + "\n" for artist in artists).encode())


class TestImportRunProtocol(AppTestCase):
    def test_create_run_abandons_only_uncommitted_artist_runs(self):
        songs_run = BulkImportRun.objects.create(kind=ImportRun.Kind.SONGS)
        first = self.api_client.post(path=RUNS).data["run_id"]

        second = self.api_client.post(path=RUNS)

        assert second.status_code == status.HTTP_201_CREATED
        assert sorted(BulkImportRun.objects.values_list("pk", flat=True)) == [songs_run.pk, second.data["run_id"]]
        assert first != second.data["run_id"]

    def test_create_run_sweeps_committed_runs_older_than_task_timeout(self):
        now = timezone.now()
        timeout = timedelta(seconds=2 * settings.Q_CLUSTER["timeout"])
        stale = BulkImportRun.objects.create(
            kind=ImportRun.Kind.ARTISTS, committed_on=now - timeout - timedelta(hours=1)
        )
        young = BulkImportRun.objects.create(
            kind=ImportRun.Kind.ARTISTS, committed_on=now - timedelta(seconds=settings.Q_CLUSTER["timeout"] * 1.5)
        )
        for run in (stale, young):
            ensure_staging_partitions(run.pk)
            ArtistImportStaging.objects.create(run_id=run.pk, part=0, musicbrainz_artist_id=BAND, data={})

        new_run = self.api_client.post(path=RUNS).data["run_id"]
        purge_orphan_staging()  # queued by the request for the worker

        assert sorted(BulkImportRun.objects.values_list("pk", flat=True)) == sorted([young.pk, new_run])
        assert list(ArtistImportStaging.objects.values_list("run_id", flat=True)) == [young.pk]

    def test_commit_other_kind_run_then_404(self):
        songs_run = BulkImportRun.objects.create(kind=ImportRun.Kind.SONGS)

        assert self.api_client.post(path=f"{RUNS}{songs_run.pk}/commit/").status_code == status.HTTP_404_NOT_FOUND

    def test_status_reports_pending_for_unknown_task(self):
        response = self.api_client.get(path=reverse("artist-list") + "import/does-not-exist/status/")

        assert response.data["status"] == "pending"

    def test_viewer_cannot_create_run(self):
        self.api_client.credentials()

        assert self.api_client.post(path=RUNS).status_code == status.HTTP_401_UNAUTHORIZED


class TestImportRunMerge(AppTestCase):
    def setUp(self):
        super().setUp()
        self.pipeline = APIClient()
        self.pipeline.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)

    def _upload(self, run_id: int, part: int, body: bytes, client=None):
        return (client or self.api_client).put(
            path=f"{RUNS}{run_id}/parts/{part}/",
            data=body,
            format=None,
            content_type="application/x-ndjson",
            HTTP_CONTENT_ENCODING="gzip",
        )

    def _upload_deletions(self, run_id: int, deleted: tuple[str, ...], client=None):
        body = _gzip_ndjson([{"musicbrainz_artist_id": mbid} for mbid in deleted])
        return (client or self.api_client).put(
            path=f"{RUNS}{run_id}/deletions/",
            data=body,
            format=None,
            content_type="application/x-ndjson",
            HTTP_CONTENT_ENCODING="gzip",
        )

    def _sync(self, *parts: list[dict], client=None, mode: str = "full", deleted: tuple[str, ...] = ()) -> dict:
        client = client or self.api_client
        run_id = client.post(path=RUNS, data={"mode": mode}).data["run_id"]
        for part, artists in enumerate(parts):
            response = self._upload(run_id, part, _gzip_ndjson(artists), client)
            assert response.status_code == status.HTTP_200_OK, response.content
            assert response.data["count"] == len(artists)
        if deleted:
            response = self._upload_deletions(run_id, deleted, client)
            assert response.status_code == status.HTTP_200_OK, response.content
        response = client.post(path=f"{RUNS}{run_id}/commit/")
        assert response.status_code == status.HTTP_202_ACCEPTED
        task = self.api_client.get(path=reverse("artist-list") + f"import/{response.data['task_id']}/status/")
        assert task.data["status"] == "success", task.data
        return task.data["result"]

    def _commit_without_worker(self) -> tuple[int, str]:
        run_id = self.api_client.post(path=RUNS).data["run_id"]
        assert self._upload(run_id, 0, _gzip_ndjson([ARTIST])).status_code == status.HTTP_200_OK
        with mock.patch("grow.view.viewset.mixin.BulkImportRunMixin.async_task"):
            task_id = self.api_client.post(path=f"{RUNS}{run_id}/commit/").data["task_id"]
        return run_id, reverse("artist-list") + f"import/{task_id}/status/"

    def test_status_requeues_merge_lost_to_worker_restart(self):
        run_id, status_path = self._commit_without_worker()
        BulkImportRun.objects.filter(pk=run_id).update(started_on=timezone.now())

        assert self.api_client.get(path=status_path).data["status"] == "pending"
        response = self.api_client.get(path=status_path).data
        assert response["status"] == "success"
        assert response["result"] == {"imported": 1, "skipped": 0, "stepTimings": ANY}
        assert response["progress"]["attempt"] == 2
        assert response["progress"]["state"] == "succeeded"
        assert Artist.objects.filter(musicbrainz_artist_id=BAND).exists()

    def test_status_leaves_queued_merge_alone(self):
        run_id, status_path = self._commit_without_worker()

        for _ in range(2):
            assert self.api_client.get(path=status_path).data["status"] == "pending"
        assert BulkImportRun.objects.filter(pk=run_id).exists()
        assert not Artist.objects.filter(musicbrainz_artist_id=BAND).exists()

    def test_import_invalidates_cached_search(self):
        assert self.api_client.get(path=reverse("artist-search"), data={"q": "pink floyd"}).data == []

        self._sync([ARTIST])

        response = self.api_client.get(path=reverse("artist-search"), data={"q": "pink floyd"})
        assert [item["name"] for item in response.data] == ["Pink Floyd"]

    def test_import_creates_artists_memberships_links_and_release_groups(self):
        assert self._sync([ARTIST, PERSON]) == {"imported": 2, "skipped": 0, "stepTimings": ANY}

        band = Artist.objects.get(musicbrainz_artist_id=BAND)
        assert (band.name, band.type, band.country, band.begin_year, band.end_year, band.ended) == (
            "Pink Floyd",
            "group",
            "GB",
            1965,
            2014,
            True,
        )
        membership = ArtistMembership.objects.get()
        assert (membership.group, membership.member.name, membership.ended, membership.roles) == (
            band,
            "Roger Waters",
            True,
            ["bass guitar"],
        )
        assert list(band.links.values_list("kind", "url")) == [("official", "https://www.pinkfloyd.com/")]
        album = Album.objects.get()
        assert (album.name, album.year, album.primary_type, album.secondary_types) == ("The Wall", "1979", "Album", [])
        assert {a.name for a in album.album_artists.all()} == {"Pink Floyd", "Roger Waters"}
        assert not ArtistImportStaging.objects.exists() and not BulkImportRun.objects.exists()

    def test_long_release_group_title_imported_verbatim(self):
        title = "x" * 890
        self._sync([{**ARTIST, "release_groups": [{**ARTIST["release_groups"][0], "title": title}]}])

        assert Album.objects.get().name == title

    def test_rename_rederives_credited_songs_search_document(self):
        self._sync([ARTIST, PERSON])
        song = self.model_fixture_factory.create_song("Money", None)
        song.artists.add(Artist.objects.get(musicbrainz_artist_id=BAND))
        rebuild_song_search()

        steps = {
            t["label"]: t["rowcount"] for t in self._sync([{**ARTIST, "name": "The Pink Floyd"}, PERSON])["stepTimings"]
        }

        assert steps["renamed_artist"] == steps["upsert_song_search"] == 1
        assert SongSearch.objects.drift() == {"missing": 0, "orphaned": 0, "stale": 0}
        assert [s.pk for s in SongSearch.objects.search("the pink money", 8)] == [song.pk]

    def test_artist_import_takes_catalogue_source_gate(self):
        with mock.patch("grow.artist.bulk_import.merge.lock_catalogue_sources") as lock_sources:
            self._sync([ARTIST, PERSON])

        lock_sources.assert_called_once_with()

    def test_album_year_change_rederives_the_artist_song_sort_key(self):
        self._sync([ARTIST, PERSON])
        album = Album.objects.get(musicbrainz_release_group_id=RELEASE_GROUP)
        song = self.model_fixture_factory.create_song("Money", None, album=album)
        song.artists.add(Artist.objects.get(musicbrainz_artist_id=BAND))
        rebuild_artist_song()
        assert ArtistSong.objects.get().album_year == 1979

        changed = {**ARTIST["release_groups"][0], "first_release_year": 1980}
        steps = {
            t["label"]: t["rowcount"]
            for t in self._sync([{**ARTIST, "release_groups": [changed]}, PERSON])["stepTimings"]
        }

        assert steps["upsert_artist_song_albums"] == 1
        assert ArtistSong.objects.get().album_year == 1980
        assert ArtistSong.objects.drift() == {"missing": 0, "orphaned": 0, "stale": 0}

    def test_rename_with_unbuilt_projection_skips_the_row_by_row_step_and_builds_in_bulk(self):
        with mock.patch("grow.artist.bulk_import.merge.queue_song_search_build"):  # the first sync would build it
            self._sync([ARTIST, PERSON])
        song = self.model_fixture_factory.create_song("Money", None)
        song.artists.add(Artist.objects.get(musicbrainz_artist_id=BAND))

        labels = {t["label"] for t in self._sync([{**ARTIST, "name": "The Pink Floyd"}, PERSON])["stepTimings"]}

        assert "upsert_song_search" not in labels
        assert SongSearchState.load().ready
        assert SongSearch.objects.drift() == {"missing": 0, "orphaned": 0, "stale": 0}
        assert [s.pk for s in SongSearch.objects.search("the pink money", 8)] == [song.pk]

    def test_reimport_updates_in_place_and_resyncs_links(self):
        self._sync([ARTIST, PERSON])
        band_uuid = Artist.objects.get(musicbrainz_artist_id=BAND).uuid
        renamed = {**ARTIST, "name": "The Pink Floyd", "links": [{"kind": "wikidata", "url": "https://wd/Q2306"}]}

        self._sync([renamed, {**PERSON, "release_groups": []}])

        band = Artist.objects.get(musicbrainz_artist_id=BAND)
        assert (band.uuid, band.name) == (band_uuid, "The Pink Floyd")
        assert list(ArtistLink.objects.values_list("kind", flat=True)) == ["wikidata"]
        assert [a.name for a in Album.objects.get().album_artists.all()] == ["The Pink Floyd"]

    def test_aliases_and_disambiguation_imported_resynced_and_cleared(self):
        self._sync([{**ARTIST, "disambiguation": "UK band", "aliases": ["Floyd", "ピンク・フロイド"]}])

        band = Artist.objects.get(musicbrainz_artist_id=BAND)
        assert band.disambiguation == "UK band"
        assert sorted(band.aliases.values_list("name", flat=True)) == ["Floyd", "ピンク・フロイド"]
        kept = ArtistAlias.objects.get(name="Floyd").pk

        self._sync([{**ARTIST, "disambiguation": None, "aliases": ["Floyd", "The Floyd", "Floyd"]}])

        band.refresh_from_db()
        assert band.disambiguation is None
        assert sorted(band.aliases.values_list("name", flat=True)) == ["Floyd", "The Floyd"]
        assert ArtistAlias.objects.get(name="Floyd").pk == kept

        self._sync([ARTIST])

        assert not band.aliases.exists()

    def test_image_imported_updated_and_cleared(self):
        def image() -> tuple:
            return tuple(
                Artist.objects.filter(musicbrainz_artist_id=BAND)
                .values_list("image_url", "image_page_url", "image_author", "image_license", "image_license_url")
                .get()
            )

        self._sync([{**ARTIST, "image": IMAGE}])

        assert image() == tuple(IMAGE[key] for key in ("url", "page_url", "author", "license", "license_url"))
        updated_on = Artist.objects.get(musicbrainz_artist_id=BAND).updated_on

        self._sync([{**ARTIST, "image": IMAGE}])

        assert Artist.objects.get(musicbrainz_artist_id=BAND).updated_on == updated_on

        self._sync([{**ARTIST, "image": {**IMAGE, "author": None, "license_url": None}}])

        assert image() == (IMAGE["url"], IMAGE["page_url"], None, IMAGE["license"], None)

        self._sync([{**ARTIST, "image": None}])

        assert image() == (None,) * 5

    def test_origin_imported_updated_and_cleared(self):
        def origin() -> tuple:
            return tuple(Artist.objects.filter(musicbrainz_artist_id=BAND).values_list(*ORIGIN_COLUMNS).get())

        self._sync([{**ARTIST, "origin": ORIGIN}])

        assert origin() == ("Liverpool", "city", "begin_area", "Q24826", -2.99, 53.41, "Q23")
        updated_on = Artist.objects.get(musicbrainz_artist_id=BAND).updated_on

        self._sync([{**ARTIST, "origin": ORIGIN}])

        assert Artist.objects.get(musicbrainz_artist_id=BAND).updated_on == updated_on

        self._sync([{**ARTIST, "origin": {**ORIGIN, "source": "area", "wikidata_id": None, "region_id": None}}])

        assert origin() == ("Liverpool", "city", "area", None, -2.99, 53.41, None)

        self._sync([ARTIST])

        assert origin() == (None,) * 7

    def test_origin_without_kind_imported(self):
        self._sync([{**ARTIST, "origin": {**ORIGIN, "kind": None}}])

        assert Artist.objects.get(musicbrainz_artist_id=BAND).origin_kind is None
        assert Artist.objects.get(musicbrainz_artist_id=BAND).origin_name == "Liverpool"

    def test_places_of_a_group_and_a_person_are_stored_from_both_sources(self):
        self._sync([{**ARTIST, "places": [FORMED_IN]}, {**PERSON, "places": [BORN_IN, WORKED_IN]}])

        places = ArtistPlace.objects.order_by("artist__musicbrainz_artist_id", "source")
        assert list(places.values_list("artist__musicbrainz_artist_id", "source", "relationship", "wikidata_id")) == [
            (uuid.UUID(BAND), "musicbrainz", "formation", "Q24826"),
            (uuid.UUID(MEMBER), "musicbrainz", "birth", "Q24826"),
            (uuid.UUID(MEMBER), "wikidata", "work", "Q84"),
        ]
        born = places.get(artist__musicbrainz_artist_id=MEMBER, source="musicbrainz")
        assert (born.name, born.kind, born.longitude, born.latitude, born.region_id, str(born.musicbrainz_area_id)) == (
            "Liverpool",
            "city",
            -2.99,
            53.41,
            "Q23",
            BORN_IN["musicbrainz_area_id"],
        )

    def test_places_updated_and_cleared(self):
        def places() -> list:
            return list(ArtistPlace.objects.order_by("source").values_list("source", "name"))

        self._sync([{**ARTIST, "places": [FORMED_IN, WORKED_IN]}])

        self._sync([{**ARTIST, "places": [{**FORMED_IN, "name": "Cambridge"}, WORKED_IN]}])

        assert places() == [("musicbrainz", "Cambridge"), ("wikidata", None)]

        self._sync([{**ARTIST, "places": []}])

        assert places() == []

        self._sync([{**ARTIST, "places": [FORMED_IN]}])
        self._sync([ARTIST])

        assert places() == []

    def test_deleted_artist_takes_its_places(self):
        self._sync([{**ARTIST, "places": [FORMED_IN]}, PERSON])
        assert ArtistPlace.objects.exists()

        self._sync([PERSON])

        assert not ArtistPlace.objects.exists()

        self._sync([{**ARTIST, "places": [FORMED_IN]}])
        assert ArtistPlace.objects.exists()
        self._sync([], mode="delta", deleted=(BAND,))

        assert not ArtistPlace.objects.exists()

    def test_deleted_artist_takes_its_aliases(self):
        self._sync([{**ARTIST, "aliases": ["Floyd"]}, PERSON])

        self._sync([PERSON])

        assert not ArtistAlias.objects.exists()

    def test_unchanged_reimport_keeps_child_rows(self):
        lines = [{**ARTIST, "places": [FORMED_IN, WORKED_IN]}, PERSON]
        models = (ArtistMembership, ArtistLink, ArtistPlace, Album.album_artists.through)
        self._sync(lines)
        before = [sorted(model.objects.values_list("pk", flat=True)) for model in models]

        self._sync(lines)

        after = [sorted(model.objects.values_list("pk", flat=True)) for model in models]
        assert after == before
        assert all(before)

    def test_reuploaded_part_replaces_its_rows(self):
        run_id = self.api_client.post(path=RUNS).data["run_id"]
        self._upload(run_id, 0, _gzip_ndjson([{**ARTIST, "name": "First"}]))

        assert self._upload(run_id, 0, _gzip_ndjson([ARTIST])).data["count"] == 1

        assert [row["name"] for row in ArtistImportStaging.objects.values_list("data", flat=True)] == ["Pink Floyd"]

    def test_part_upload_streams_through_flushing_writer_with_debug_cursor(self):
        """DEBUG (dev seed) wraps cursors in CursorDebugWrapper, whose `copy` rejects `writer=`."""
        run_id = self.api_client.post(path=RUNS).data["run_id"]

        with (
            CaptureQueriesContext(connection),  # forces the debug cursor like DEBUG=True
            mock.patch.object(FlushingWriter, "write", autospec=True, side_effect=FlushingWriter.write) as write,
        ):
            response = self._upload(run_id, 0, _gzip_ndjson([ARTIST]))

        assert response.data["count"] == 1
        assert ArtistImportStaging.objects.filter(run_id=run_id, part=0).count() == 1
        write.assert_called()

    def test_part_upload_memory_does_not_grow_with_part_size(self):
        """A server slower than the client must not make the worker buffer the part (prod OOM on 250k-row parts)."""

        def part(rows: int) -> bytes:
            line = (json.dumps({**ARTIST, "release_groups": ARTIST["release_groups"] * 40}) + "\n").encode()
            body = io.BytesIO()
            with gzip.GzipFile(fileobj=body, mode="wb") as gz:
                for _ in range(rows):
                    gz.write(line)
            return body.getvalue()

        def peak_rss_mb() -> float:
            return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1e6 if sys.platform == "darwin" else 1e3)

        small, large = part(500), part(10_000)  # ~3 MB and ~50 MB uncompressed
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE FUNCTION slow_staging() RETURNS trigger AS $$ BEGIN PERFORM pg_sleep(0.0002); RETURN NEW; END "
                "$$ LANGUAGE plpgsql"
            )
            cursor.execute(
                "CREATE TRIGGER slow_staging BEFORE INSERT ON grow_artist_import_staging "
                "FOR EACH ROW EXECUTE FUNCTION slow_staging()"
            )
        run_id = self.api_client.post(path=RUNS).data["run_id"]
        # psycopg's Linux default, so the check also bites on macOS.
        with mock.patch("psycopg._copy.PREFER_FLUSH", False):
            assert self._upload(run_id, 0, small).data["count"] == 500
            # ponytail: ru_maxrss is a process-wide high-water mark, so an earlier peak can mask growth here.
            baseline = peak_rss_mb()
            assert self._upload(run_id, 1, large).data["count"] == 10_000

        assert peak_rss_mb() - baseline < 10

    def test_artist_missing_from_run_deleted_unless_credited(self):
        factory = self.model_fixture_factory
        credited = factory.create_artist("Credited")
        factory.create_song(title="Song", genre=None, artists=[credited])
        factory.create_artist("Stale")
        self._sync([ARTIST, PERSON])
        rebuild_artist_selection_counts()

        self._sync([{**PERSON, "release_groups": []}])

        assert sorted(Artist.objects.values_list("_name", flat=True)) == ["Credited", "Roger Waters"]
        ok, report = check_artist_selection_counts()
        assert ok, report
        assert not ArtistMembership.objects.exists() and not ArtistLink.objects.exists()
        assert not Album.objects.exists()

    def test_delta_run_upserts_and_deletes_only_listed_uncredited_artists(self):
        factory = self.model_fixture_factory
        credited = factory.create_artist("Credited", musicbrainz_artist_id=OTHER)
        factory.create_song(title="Song", genre=None, artists=[credited])
        self._sync([ARTIST, PERSON])
        factory.create_artist("Unlisted")

        result = self._sync([{**PERSON, "name": "Waters"}], mode="delta", deleted=(BAND, OTHER))

        assert result == {"imported": 1, "skipped": 0, "stepTimings": ANY}
        assert sorted(Artist.objects.values_list("_name", flat=True)) == ["Credited", "Unlisted", "Waters"]
        assert not ArtistMembership.objects.exists()

    def test_delta_run_with_nothing_to_do_succeeds(self):
        self.model_fixture_factory.create_artist("Kept")

        assert self._sync([], mode="delta") == {"imported": 0, "skipped": 0, "stepTimings": ANY}
        assert Artist.objects.count() == 1

    def test_invalid_part_then_400_and_nothing_staged(self):
        run_id = self.api_client.post(path=RUNS).data["run_id"]
        invalid = [
            b"not gzip",
            _gzip_ndjson([{**ARTIST, "musicbrainz_artist_id": "nope"}]),
            _gzip_ndjson([{**ARTIST, "type": "band"}]),
            _gzip_ndjson([{**ARTIST, "links": [{"kind": "myspace", "url": "https://myspace.com"}]}]),
            _gzip_ndjson([{**ARTIST, "release_groups": [{**ARTIST["release_groups"][0], "title": ""}]}]),
            _gzip_ndjson([{**ARTIST, "release_groups": [{**ARTIST["release_groups"][0], "title": "x" * 2049}]}]),
            _gzip_ndjson([{**ARTIST, "aliases": "Floyd"}]),
            _gzip_ndjson([{**ARTIST, "aliases": ["Floyd", ""]}]),
            _gzip_ndjson([{**ARTIST, "aliases": ["x" * 2049]}]),
            _gzip_ndjson([{**ARTIST, "disambiguation": ""}]),
            _gzip_ndjson([{**ARTIST, "disambiguation": 3}]),
            _gzip_ndjson([{**ARTIST, "origin": "Liverpool"}]),
            _gzip_ndjson([{**ARTIST, "origin": {**ORIGIN, "name": ""}}]),
            _gzip_ndjson([{**ARTIST, "origin": {**ORIGIN, "kind": ""}}]),
            _gzip_ndjson([{**ARTIST, "origin": {**ORIGIN, "source": "birthplace"}}]),
            _gzip_ndjson([{**ARTIST, "origin": {**ORIGIN, "wikidata_id": "24826"}}]),
            _gzip_ndjson([{**ARTIST, "origin": {**ORIGIN, "latitude": None}}]),
            _gzip_ndjson([{**ARTIST, "origin": {**ORIGIN, "longitude": 181}}]),
            _gzip_ndjson([{**ARTIST, "places": [BORN_IN, {**BORN_IN, "name": "Other"}]}]),
            _gzip_ndjson(
                [
                    {
                        **ARTIST,
                        "places": [BORN_IN, {**BORN_IN, "musicbrainz_area_id": BORN_IN["musicbrainz_area_id"].upper()}],
                    }
                ]
            ),
            _gzip_ndjson([{**ARTIST, "places": [WORKED_IN, WORKED_IN]}]),
        ]

        codes = [self._upload(run_id, 0, body).status_code for body in invalid]

        assert codes == [status.HTTP_400_BAD_REQUEST] * len(invalid)
        assert not ArtistImportStaging.objects.exists()

    def test_empty_run_fails_and_keeps_artists(self):
        self.model_fixture_factory.create_artist("Kept")
        run_id = self.api_client.post(path=RUNS).data["run_id"]

        response = self.api_client.post(path=f"{RUNS}{run_id}/commit/")

        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        assert list(Artist.objects.values_list("_name", flat=True)) == ["Kept"]
        assert not BulkImportRun.objects.exists()

    def test_pipeline_commit_recorded_and_admin_not(self):
        self._sync([ARTIST])
        assert not ImportRun.objects.exists()

        self._sync([ARTIST], client=self.pipeline)

        assert list(ImportRun.objects.values_list("kind", "count", "skipped_count")) == [("artists", 1, 0)]
        timings = {step["label"]: step for step in ImportRun.objects.get().step_timings}
        assert timings["artist_import"]["rowcount"] == 1
        assert timings["delete_orphan_albums"]["ms"] >= 0
