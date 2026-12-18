import gzip
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core.cache import cache
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient
from the_music_tree_genre_kit.criteria.CriteriaTreeName import CriteriaTreeName
from the_music_tree_genre_kit.genre_graph.models import GenreGraphDataset, GenreGraphNode

from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.import_run.ImportRun import ImportRun
from grow.model.region_map.RegionMapFile import RegionMapFile
from grow.model.region_map.RegionMapSnapshot import RegionMapSnapshot
from grow.region_map.bulk_import.merge import _check_version, _unsafe_integers
from grow.region_map.bulk_import.part_loader import canonical_bytes
from grow.region_map.bulk_import.RegionMapFileStaging import RegionMapFileStaging
from tests.utils.AppTestCase import AppTestCase
from tests.utils.openapi import assert_response_matches_schema, committed_schema, wire_fixture, wire_validator

INDEX = reverse("region-map-index")
RUNS = INDEX + "import-runs/"
GENRE = "Q11399"
LOCAL_OVERVIEW = "LOCAL:region-q10690"
TRADITION = "Q1062400"
TILESET = "a" * 64
GRAPH_FIXTURE = Path(__file__).parents[3] / "packages/grow-contracts/tests/fixtures/region_map/transfer_1713.graph.json"


def test_unsafe_integers_name_their_path_and_skip_booleans():
    document = {"a": [1, 2**53, True], "b": {"c": -(2**53)}, "d": 2**53 - 1, "e": 2.0**53, "f": 1.5}

    assert list(_unsafe_integers(document, "index")) == ["index.a[1]", "index.b.c", "index.e"]


def test_index_without_schema_version_is_refused_with_its_reason():
    index = _index()
    del index["schemaVersion"]

    with pytest.raises(ValueError, match=r"index\.json has no schemaVersion; only version 2 is accepted"):
        _check_version(index)


def _sha256(document: dict) -> str:
    return hashlib.sha256(canonical_bytes(document)).hexdigest()


def _region(region_id: str = "Q142", genres: list[dict] | None = None, **overrides) -> dict:
    """A drawn region under the world root, with one global genre unless `genres` says otherwise."""
    region = {
        "id": region_id,
        "name": region_id,
        "startYear": 1600,
        "endYear": None,
        "parents": [{"id": "world", "relation": "political", "startYear": None, "endYear": None}],
        "drawingId": f"drawing-{region_id}",
        "bbox": [0, 0, 1, 1],
        "centroid": [0.5, 0.5],
        "overviewItemId": None,
        "inheritedOverviewItemId": None,
        "genres": [{"itemId": GENRE, "relation": "global"}] if genres is None else genres,
        "songCount": 1,
        "genreCount": 1,
    }
    return region | overrides


def _index(regions: list[dict] | None = None, **overrides) -> dict:
    return {
        "schemaVersion": 2,
        "buildYear": 2026,
        "minYear": 1600,
        "maxYear": 2000,
        "tileset": TILESET,
        "genreHomes": {},
        "regions": [_region()] if regions is None else regions,
    } | overrides


def _graph() -> dict:
    return json.loads(GRAPH_FIXTURE.read_text(encoding="utf-8"))


def _line(path: str, document: dict) -> dict:
    return {"path": path, "sha256": _sha256(document), "document": document}


def _parts(index: dict | None = None, alerts: list[dict] | None = None):
    """One part with the two files every run carries."""
    return [
        [
            _line("index.json", index or _index()),
            _line("synthesized_overview_alerts.json", {"alerts": alerts or []}),
        ]
    ]


def _gzip_ndjson(lines: list[dict]) -> bytes:
    return gzip.compress("".join(json.dumps(line) + "\n" for line in lines).encode())


def _bind_graph_genre(genre: Genre, item_id: str, *, active: bool = True) -> None:
    dataset, _ = GenreGraphDataset.objects.get_or_create(
        key="grow", defaults={"contract_version": 7, "curation_exported_on": datetime(2026, 1, 1, tzinfo=UTC)}
    )
    node = GenreGraphNode.objects.create(
        dataset=dataset, identity=item_id, is_active=active, is_umbrella=False, is_overview=False
    )
    Genre.objects.filter(pk=genre.pk).update(graph_node=node, genre_graph_id=item_id)


def test_ndjson_wire_schema_matches_the_gzip_part_and_document_paths():
    document = committed_schema()
    operation = document["paths"][f"{RUNS}{{run_id}}/parts/{{part}}/"]["put"]
    media = operation["requestBody"]["content"]["application/x-ndjson"]
    validator = wire_validator(document, media["x-ndjson-item-schema"])
    lines = [
        _line("index.json", _graph()),
        _line("synthesized_overview_alerts.json", wire_fixture("synthesized-overview-alerts")),
    ]

    for line in gzip.decompress(_gzip_ndjson(lines)).splitlines():
        validator.validate(json.loads(line))
    assert not validator.is_valid(_line("index.json", {"regions": []}))


def _file(body: bytes) -> str:
    sha256 = hashlib.sha256(body).hexdigest()
    compressed = gzip.compress(body)
    RegionMapFile.objects.get_or_create(sha256=sha256, defaults={"body": compressed, "size": len(compressed)})
    return sha256


def _snapshot(body: bytes) -> RegionMapSnapshot:
    return RegionMapSnapshot.objects.create(checksum=_file(body))


ALERT = {"regionId": "Q142", "itemId": "LOCAL:region-q142", "reason": "superseded", "targetItemId": GENRE}


class TestRegionMapReads(AppTestCase):
    def setUp(self):
        super().setUp()
        self.public = APIClient()

    def test_index_without_snapshot_then_404(self):
        response = self.public.get(INDEX)
        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert_response_matches_schema(response, INDEX)

    def test_index_served_gzip_with_etag_then_304(self):
        snapshot = _snapshot(b'{"regions":[]}')

        response = self.public.get(INDEX, HTTP_ACCEPT_ENCODING="gzip, br")

        assert response.status_code == status.HTTP_200_OK
        assert response["ETag"] == f'"{snapshot.checksum}-gzip"'
        assert response["Cache-Control"] == "no-cache"
        assert response["Content-Encoding"] == "gzip"
        assert response["Content-Type"] == "application/json"
        assert gzip.decompress(response.content) == b'{"regions":[]}'
        revalidated = self.public.get(
            INDEX, HTTP_ACCEPT_ENCODING="gzip", HTTP_IF_NONE_MATCH=f'W/"{snapshot.checksum}-gzip"'
        )
        assert revalidated.status_code == status.HTTP_304_NOT_MODIFIED
        assert revalidated["ETag"] == f'"{snapshot.checksum}-gzip"'

    def test_index_fixture_matches_both_public_representations(self):
        document = wire_fixture("region-map-graph")
        _snapshot(json.dumps(document).encode())

        for encoding in ("identity", "gzip"):
            response = self.public.get(INDEX, HTTP_ACCEPT_ENCODING=encoding)
            assert response.status_code == status.HTTP_200_OK
            assert assert_response_matches_schema(response, INDEX) == document
            assert response.get("Content-Encoding") == ("gzip" if encoding == "gzip" else None)
            revalidated = self.public.get(INDEX, HTTP_ACCEPT_ENCODING=encoding, HTTP_IF_NONE_MATCH=response["ETag"])
            assert revalidated.status_code == status.HTTP_304_NOT_MODIFIED
            assert_response_matches_schema(revalidated, INDEX)

    def test_each_encoding_revalidates_only_with_its_own_etag(self):
        snapshot = _snapshot(b'{"regions":[]}')
        plain, gzipped = f'"{snapshot.checksum}"', f'"{snapshot.checksum}-gzip"'

        identity = self.public.get(INDEX, HTTP_ACCEPT_ENCODING="identity", HTTP_IF_NONE_MATCH=gzipped)
        compressed = self.public.get(INDEX, HTTP_ACCEPT_ENCODING="gzip", HTTP_IF_NONE_MATCH=plain)

        assert identity.status_code == status.HTTP_200_OK
        assert identity["ETag"] == plain
        assert identity.content == b'{"regions":[]}'
        assert compressed.status_code == status.HTTP_200_OK
        assert compressed["ETag"] == gzipped
        assert self.public.get(INDEX, HTTP_IF_NONE_MATCH=plain).status_code == status.HTTP_304_NOT_MODIFIED

    def test_gzip_follows_accept_encoding_q_values(self):
        _snapshot(b'{"regions":[]}')
        cases = {
            "gzip;q=0": False,
            "gzip;q=0, *": False,
            "br, gzip;q=0.5": True,
            "x-gzip": True,
            "*": True,
            "*;q=0": False,
            "gzip;q=abc": False,
            "deflate, br": False,
            "GZIP; Q=1": True,
        }
        for accept_encoding, gzipped in cases.items():
            with self.subTest(accept_encoding=accept_encoding):
                response = self.public.get(INDEX, HTTP_ACCEPT_ENCODING=accept_encoding)

                assert response.has_header("Content-Encoding") is gzipped

    def test_latest_snapshot_is_served(self):
        _snapshot(b'{"regions":[1]}')
        latest = _snapshot(b'{"regions":[2]}')

        assert self.public.get(INDEX)["ETag"] == f'"{latest.checksum}"'

    def test_file_route_removed(self):
        assert self.public.get(INDEX + "files/" + "0" * 64 + "/").status_code == status.HTTP_404_NOT_FOUND

    def test_viewer_cannot_create_run(self):
        assert self.public.post(path=RUNS).status_code == status.HTTP_401_UNAUTHORIZED


class TestRegionMapAttachable(AppTestCase):
    def test_without_snapshot_then_404(self):
        url = reverse("region-map-attachable")
        response = APIClient().get(url)
        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert_response_matches_schema(response, url)


class TestRegionMapGenres(AppTestCase):
    URL = INDEX + "genres/"

    def setUp(self):
        super().setUp()
        cache.clear()
        self.public = APIClient()

    def _index_with(self, *, genres: list[str], overview: str | None = None) -> None:
        region = {
            "id": "france",
            "genres": [{"itemId": item_id, "relation": "global"} for item_id in genres],
            "overviewItemId": overview,
            "inheritedOverviewItemId": None,
        }
        _snapshot(json.dumps({"regions": [region], "tileset": TILESET}).encode())

    def test_without_snapshot_then_404(self):
        response = self.public.get(self.URL)
        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert_response_matches_schema(response, self.URL)

    def test_lists_referenced_genres_only_and_skips_unknown_ids(self):
        chanson = self.model_fixture_factory.create_genre("Chanson", user=None, wikidata_id="Q1")
        self.model_fixture_factory.create_genre("Unreferenced", user=None, wikidata_id="Q2")
        self._index_with(genres=["Q1", "Q404"])

        response = self.public.get(self.URL)

        assert response.status_code == status.HTTP_200_OK
        assert assert_response_matches_schema(response, self.URL) == [
            {
                "itemId": "Q1",
                "uuid": str(chanson.uuid),
                "name": "Chanson",
                "treeName": CriteriaTreeName.GLOBAL,
                "genrePlaylistUuid": str(chanson.criteria_playlist.uuid),
                "isUmbrella": False,
                "viewsCount": 0,
            }
        ]

    def test_overview_is_included(self):
        self.model_fixture_factory.create_genre("Music of France", user=None, wikidata_id="Q9")
        self._index_with(genres=[], overview="Q9")

        assert [row["itemId"] for row in self.public.get(self.URL).json()] == ["Q9"]

    def test_graph_identity_takes_precedence_over_legacy_wikidata_ids(self):
        bound = self.model_fixture_factory.create_genre("Published regional genre", wikidata_id="Q3")
        _bind_graph_genre(bound, "Q1")
        retired = self.model_fixture_factory.create_genre("Retired regional genre", wikidata_id="Q4")
        _bind_graph_genre(retired, "Q2", active=False)
        self.model_fixture_factory.create_genre("Legacy Q1", wikidata_id="Q1")
        self.model_fixture_factory.create_genre("Legacy Q2", wikidata_id="Q2")
        self._index_with(genres=["Q1", "Q2", "Q3", "Q4"])

        assert [(row["itemId"], row["uuid"]) for row in self.public.get(self.URL).json()] == [("Q1", str(bound.uuid))]

    def test_conditional_response_skips_cached_payload_and_serialization(self):
        self.model_fixture_factory.create_genre("Chanson", user=None, wikidata_id="Q1")
        self._index_with(genres=["Q1"])
        initial = self.public.get(self.URL)
        cache.clear()
        with (
            patch("grow.view.region_map.cache.get", side_effect=AssertionError("must not load payload")),
            patch("grow.view.region_map.serialize_lexicon", side_effect=AssertionError("must not serialize")),
        ):
            for validator in (initial["ETag"], "W/" + initial["ETag"], '"other", ' + initial["ETag"], "*"):
                response = self.public.get(self.URL, HTTP_IF_NONE_MATCH=validator)
                assert response.status_code == status.HTTP_304_NOT_MODIFIED
                assert_response_matches_schema(response, self.URL)
                for header in ("ETag", "Cache-Control"):
                    assert response[header] == initial[header]

    def test_snapshot_change_invalidates_validator(self):
        self._index_with(genres=["Q1"])
        initial = self.public.get(self.URL)
        RegionMapSnapshot.objects.all().delete()
        self._index_with(genres=["Q2"])
        response = self.public.get(self.URL, HTTP_IF_NONE_MATCH=initial["ETag"])
        assert response.status_code == status.HTTP_200_OK
        assert response["ETag"] != initial["ETag"]

    def test_rename_invalidates_cached_lexicon(self):
        genre = self.model_fixture_factory.create_genre("Chanson", user=None, wikidata_id="Q1")
        self._index_with(genres=["Q1"])
        initial = self.public.get(self.URL)
        assert initial.json()[0]["name"] == "Chanson"

        type(genre).objects.update_instance(genre, actor=None, name="Chanson française")

        response = self.public.get(self.URL, HTTP_IF_NONE_MATCH=initial["ETag"])
        assert response.status_code == status.HTTP_200_OK
        assert response["ETag"] != initial["ETag"]
        assert response.json()[0]["name"] == "Chanson française"


class TestRegionMapImportRun(AppTestCase):
    def setUp(self):
        super().setUp()
        self.pipeline = APIClient()
        self.pipeline.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)
        self.model_fixture_factory.create_genre("Rock", wikidata_id=GENRE)

    def _upload(self, run_id: int, part: int, lines: list[dict], client=None):
        return (client or self.api_client).put(
            path=f"{RUNS}{run_id}/parts/{part}/",
            data=_gzip_ndjson(lines),
            format=None,
            content_type="application/x-ndjson",
            HTTP_CONTENT_ENCODING="gzip",
        )

    def _commit(self, parts: list[list[dict]], client=None, mode: str = "full"):
        client = client or self.api_client
        run_id = client.post(path=RUNS, data={"mode": mode}).data["run_id"]
        for part, lines in enumerate(parts):
            response = self._upload(run_id, part, lines, client)
            assert response.status_code == status.HTTP_200_OK, response.content
        return client.post(path=f"{RUNS}{run_id}/commit/")

    def _sync(self, parts: list[list[dict]], client=None) -> dict:
        response = self._commit(parts, client)
        assert response.status_code == status.HTTP_202_ACCEPTED
        task = self.api_client.get(path=INDEX + f"import/{response.data['task_id']}/status/")
        assert task.data["status"] == "success", task.data
        body = assert_response_matches_schema(task, INDEX + "import/{task_id}/status/")
        return body["result"]

    def _refused(self, parts: list[list[dict]]) -> None:
        assert self._commit(parts).status_code == status.HTTP_500_INTERNAL_SERVER_ERROR

    def test_round_trip_serves_index(self):
        result = self._sync(_parts())

        assert result == {"imported": 1, "skipped": 0}
        index = APIClient().get(INDEX)
        assert json.loads(index.content) == _index()
        assert not RegionMapFileStaging.objects.exists()
        assert not BulkImportRun.objects.exists()

    def test_v2_round_trip_serves_complete_graph(self):
        graph = _graph()
        lines = [
            _line("index.json", graph),
            _line("synthesized_overview_alerts.json", {"alerts": []}),
        ]

        result = self._sync([lines])

        assert result == {"imported": 4, "skipped": 0}
        response = APIClient().get(INDEX)
        assert json.loads(response.content) == graph
        assert response.content == canonical_bytes(graph)
        snapshot = RegionMapSnapshot.objects.get()
        assert [region["id"] for region in json.loads(response.content)["regions"]] == ["A", "B", "X", "Z"]
        assert self._sync([lines]) == {"imported": 0, "skipped": 4}
        assert RegionMapSnapshot.objects.get() == snapshot

    def test_v2_integers_outside_the_javascript_safe_range_are_refused(self):
        graph = _graph()
        for max_year in (2**53, 2.0**53):
            graph["maxYear"] = max_year
            lines = [_line("index.json", graph), _line("synthesized_overview_alerts.json", {"alerts": []})]
            self._refused([lines])
        assert not RegionMapSnapshot.objects.exists()

    def test_wrong_sha256_then_400_and_nothing_staged(self):
        run_id = self.api_client.post(path=RUNS).data["run_id"]
        document = _index()
        invalid = [
            [{**_line("index.json", document), "sha256": _sha256({})}],
            [{**_line("index.json", document), "sha256": "nope"}],
            [{"path": "index.json", "document": document}],
            [{**_line("", document)}],
            [{**_line("index.json", document), "document": [document]}],
        ]

        codes = [self._upload(run_id, 0, lines).status_code for lines in invalid]

        assert codes == [status.HTTP_400_BAD_REQUEST] * len(invalid)
        assert not RegionMapFileStaging.objects.exists()

    def test_schema_version_must_be_2_and_the_file_set_exact(self):
        self._sync(_parts(alerts=[ALERT]))
        kept = RegionMapSnapshot.objects.get()
        graph = _graph()
        without_version = _index()
        del without_version["schemaVersion"]
        alerts = _line("synthesized_overview_alerts.json", {"alerts": []})
        refused = [
            _parts(without_version),
            _parts(_index(schemaVersion=1)),
            _parts(_index(schemaVersion=True)),
            _parts(_index(schemaVersion="2")),
            _parts(_index(schemaVersion=3)),
            _parts(_index(schemaVersion=2.0)),
            _parts(_index(schemaVersion=None)),
            [[_line("index.json", graph), _line("hidden_regions.json", {"regions": []}), alerts]],
            [[_line("index.json", graph)]],
            [[_line("index.json", {**graph, "tileset": "nope"}), alerts]],
        ]

        for parts in refused:
            self._refused(parts)

        assert list(RegionMapSnapshot.objects.all()) == [kept]
        assert CurationReviewItem.objects.get().reason == "synthetic_overview_superseded"
        assert not RegionMapFileStaging.objects.exists()

    def test_invalid_run_fails_and_keeps_snapshot(self):
        self._sync(_parts())
        kept = RegionMapSnapshot.objects.get()
        files = _parts()[0]
        invalid = [
            [files[:1]],
            [files[1:]],
            [[*files, _line("geometry/world.geojson", {"type": "FeatureCollection"})]],
            [[*files, _line("other.json", _index())]],
            [[_line("index.json", files[1]["document"]), *files[1:]]],
            _parts(_index(tileset=None)),
            _parts(_index(tileset="nope")),
            _parts(_index(files={"geometry/world.geojson": TILESET})),
        ]

        for parts in invalid:
            self._refused(parts)

        assert list(RegionMapSnapshot.objects.all()) == [kept]
        assert not RegionMapFileStaging.objects.exists()

    def test_documents_are_validated_against_their_schema(self):
        index = _index()
        invalid = {
            "index.json": [
                {**index, "synthesizedOverviewAlerts": []},
                {**index, "hiddenRegions": []},
                {key: value for key, value in index.items() if key != "minYear"},
                _index([{key: value for key, value in _region().items() if key != "songCount"}]),
                _index([_region(boundaryStatus="available")]),
                _index([_region(bbox=None)]),
                _index([_region(genres=[{"itemId": GENRE, "relation": "origin"}])]),
                _index([_region(childIds=["Q1"])]),
            ],
            "synthesized_overview_alerts.json": [
                {"alerts": [], "other": 1},
                {"alerts": {}},
                {"alerts": [{**ALERT, "reason": "bogus"}]},
                {"alerts": [{**ALERT, "itemId": "Q142"}]},
                {"alerts": [{key: value for key, value in ALERT.items() if key != "targetItemId"}]},
            ],
        }
        for path, documents in invalid.items():
            for document in documents:
                files = {line["path"]: line for line in _parts()[0]}
                files[path] = _line(path, document)
                self._refused([list(files.values())])
        assert not RegionMapSnapshot.objects.exists()

    def test_unknown_genre_fails_but_tradition_allowed(self):
        unknown = [{"itemId": "Q404", "relation": "global"}]
        tradition = [{"itemId": TRADITION, "relation": "tradition"}]

        self._refused(_parts(_index([_region(genres=unknown)])))
        assert not RegionMapSnapshot.objects.exists()
        assert self._sync(_parts(_index([_region(genres=tradition)])))["imported"] == 1

    def test_genre_homes_must_be_grow_genres_and_reach_the_lexicon(self):
        self._refused(_parts(_index(genreHomes={"Q404": ["Q142"]})))
        assert not RegionMapSnapshot.objects.exists()

        jazz = self.model_fixture_factory.create_genre("Jazz", wikidata_id="Q8341")
        assert self._sync(_parts(_index([_region(genres=[])], genreHomes={"Q8341": ["Q142"]})))["imported"] == 1
        response = APIClient().get(reverse("region-map-genres"))
        (row,) = assert_response_matches_schema(response, reverse("region-map-genres"))
        assert (row["itemId"], row["uuid"]) == ("Q8341", str(jazz.uuid))

    def test_publishes_and_serves_a_graph_overview_without_a_wikidata_id(self):
        genre = self.model_fixture_factory.create_genre("Music of the region", tree_name=CriteriaTreeName.REGIONAL)
        _bind_graph_genre(genre, LOCAL_OVERVIEW)
        index = _index(
            [
                _region(genres=[{"itemId": LOCAL_OVERVIEW, "relation": "regional"}], overviewItemId=LOCAL_OVERVIEW),
                _region("Q2", genres=[], inheritedOverviewItemId=LOCAL_OVERVIEW),
            ]
        )

        assert self._sync(_parts(index))["imported"] == 2
        response = APIClient().get(reverse("region-map-genres"))
        (row,) = assert_response_matches_schema(response, reverse("region-map-genres"))
        assert (row["itemId"], row["uuid"]) == (LOCAL_OVERVIEW, str(genre.uuid))
        assert "wikidataId" not in row

        kept = RegionMapSnapshot.objects.get()
        index["regions"][1]["inheritedOverviewItemId"] = "LOCAL:missing-overview"
        self._refused(_parts(index))
        assert list(RegionMapSnapshot.objects.all()) == [kept]

    def test_overview_item_id_must_be_a_listed_non_tradition_genre(self):
        self._refused(_parts(_index([_region(overviewItemId="Q404")])))
        assert not RegionMapSnapshot.objects.exists()
        assert self._sync(_parts(_index([_region(overviewItemId=GENRE)])))["imported"] == 1

    def test_parents_must_name_an_existing_region_or_the_world(self):
        parent = {"id": "Q404", "relation": "political", "startYear": None, "endYear": None}
        self._refused(_parts(_index([_region(parents=[parent])])))
        assert not RegionMapSnapshot.objects.exists()

        child = _region("Q2", parents=[{**parent, "id": "Q142"}])
        assert self._sync(_parts(_index([_region(), child])))["imported"] == 2

    def test_inverted_lifespan_keeps_existing_snapshot(self):
        self._sync(_parts())
        kept = RegionMapSnapshot.objects.get()

        self._refused(_parts(_index([_region("Q1009", startYear=1972, endYear=1960)])))

        assert RegionMapSnapshot.objects.get() == kept
        assert json.loads(APIClient().get(INDEX).content) == _index()

    def test_alerts_replace_the_synthetic_overview_review_items(self):
        self._sync(_parts(alerts=[ALERT]))

        item = CurationReviewItem.objects.get()
        assert (item.item_id, item.reason, item.target_item_id, item.list_name) == (
            "LOCAL:region-q142",
            "synthetic_overview_superseded",
            GENRE,
            None,
        )
        self._sync(_parts())
        assert not CurationReviewItem.objects.exists()

    def test_alerts_are_replaced_when_the_index_is_unchanged(self):
        self._sync(_parts(alerts=[ALERT]))
        self._sync(_parts())

        assert not CurationReviewItem.objects.exists()
        assert RegionMapSnapshot.objects.count() == 1

    def test_alerts_are_not_stored_or_served(self):
        self._sync(_parts(alerts=[ALERT]))

        assert RegionMapFile.objects.count() == 1
        assert "synthesizedOverviewAlerts" not in json.loads(APIClient().get(INDEX).content)

    def test_region_without_boundary_retains_identity_and_genres(self):
        undrawn = _region("JO", drawingId=None, bbox=None, centroid=None)
        index = _index([_region(), undrawn])

        assert self._sync(_parts(index))["imported"] == 2
        assert json.loads(APIClient().get(INDEX).content) == index

    def test_delta_run_refused_at_creation(self):
        response = self.api_client.post(path=RUNS, data={"mode": "delta"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not BulkImportRun.objects.exists()

    def test_unchanged_index_skipped_and_recorded_for_pipeline_only(self):
        self._sync(_parts())
        assert not ImportRun.objects.exists()

        assert self._sync(_parts(), client=self.pipeline) == {"imported": 0, "skipped": 1}

        assert RegionMapSnapshot.objects.count() == 1
        assert RegionMapFile.objects.count() == 1
        assert list(ImportRun.objects.values_list("kind", "count", "skipped_count")) == [("region_map", 1, 1)]

    def test_changed_import_recorded_and_linked_to_snapshot(self):
        self._sync(_parts(), client=self.pipeline)

        run = ImportRun.objects.get()
        assert (run.kind, run.count, run.skipped_count) == ("region_map", 1, None)
        assert RegionMapSnapshot.objects.get().import_run == run

    def test_new_index_replaces_snapshot_and_drops_old_files(self):
        self._sync(_parts())
        self._sync(_parts(_index(tileset="b" * 64)))

        assert json.loads(APIClient().get(INDEX).content)["tileset"] == "b" * 64
        assert RegionMapSnapshot.objects.count() == 1
        assert RegionMapFile.objects.count() == 1

    def test_failed_publication_keeps_previous_alerts(self):
        self._sync(_parts(alerts=[ALERT]))
        # A changed index, so the merge reaches the publication (an unchanged one is skipped before it).
        with patch.object(RegionMapFile.objects, "bulk_create", side_effect=RuntimeError("publication failed")):
            response = self._commit(_parts(_index(tileset="b" * 64), alerts=[]))

        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        assert CurationReviewItem.objects.get().reason == "synthetic_overview_superseded"
        assert RegionMapSnapshot.objects.get().checksum == _sha256(_index())

    def test_v2_attachable_lists_every_node_with_its_period(self):
        self._sync([[_line("index.json", _graph()), _line("synthesized_overview_alerts.json", {"alerts": []})]])

        response = APIClient().get(reverse("region-map-attachable"))
        targets = response.json()
        assert_response_matches_schema(response, reverse("region-map-attachable"))

        assert [target["id"] for target in targets] == ["A", "B", "X", "Z"]
        assert all(set(target) == {"id", "name", "startYear", "endYear"} for target in targets)
        assert targets[2] == {"id": "X", "name": "X", "startYear": 1600, "endYear": None}
