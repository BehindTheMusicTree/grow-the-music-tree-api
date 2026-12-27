from copy import deepcopy

import pytest
import yaml
from django.urls import resolve, reverse
from djangorestframework_camel_case.util import camelize
from drf_spectacular.drainage import GENERATOR_STATS
from drf_spectacular.generators import SchemaGenerator
from drf_spectacular.validation import validate_schema
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012
from the_music_tree_grow_contracts import first_error

from grow.model.history.HistoryAction import HistoryAction
from grow.model.import_run.ImportRun import ImportRun
from grow.openapi.documents import GROW_DOCUMENTS, adapt_document, component_ref
from grow.openapi.views import CachedSchemaView
from tests.utils.openapi import (
    CONDITIONAL_RESPONSE_FIELDS,
    committed_schema,
    optional_response_properties,
    wire_fixture,
    wire_validator,
)


@pytest.fixture(scope="module")
def schema() -> dict:
    return SchemaGenerator().get_schema(request=None, public=True)


def test_history_action_enum_lists_every_action(schema):
    """Clients generate their `action` type from this enum, so it must follow the model."""
    assert schema["components"]["schemas"]["HistoryAction"]["enum"] == [a.value for a in HistoryAction]


def _ok_body(schema: dict, path: str, method: str = "get") -> dict:
    return schema["paths"][path][method]["responses"]["200"]["content"]["application/json"]["schema"]


@pytest.mark.parametrize("path", ["/v1/genres/{uuid}/history/", "/v1/library/songs/{uuid}/history/"])
def test_history_returns_a_bare_list_of_typed_entries(schema, path):
    body = _ok_body(schema, path)
    assert body["type"] == "array"
    assert body["items"]["$ref"].endswith("/HistoryEntryDetailed")
    assert [p["name"] for p in schema["paths"][path]["get"]["parameters"]] == ["uuid"]


@pytest.mark.parametrize(
    "path",
    [
        "/v1/genres/search/",
        "/v1/genres/name-conflicts/",
        "/v1/genres/{uuid}/link-suggestions/",
        "/v1/library/songs/search/",
        "/v1/artists/search/",
        "/v1/artists/{uuid}/genre-counts/",
    ],
)
def test_unpaginated_actions_are_documented_as_arrays(schema, path):
    """These actions answer a bare list: neither the pagination envelope nor the list filters apply."""
    assert _ok_body(schema, path)["type"] == "array"
    names = {p["name"] for p in schema["paths"][path]["get"].get("parameters", [])}
    assert not names & {"page", "page_size", "with_total", "cursor", "ordering", "created_on"}


def test_response_properties_are_required_unless_documented(schema):
    """DRF emits every readable field: an optional response property must be a documented conditional key."""
    assert optional_response_properties(schema) == CONDITIONAL_RESPONSE_FIELDS


def test_unimplemented_model_actions_are_not_documented(schema):
    """Albums implement list, retrieve and destroy: the kit routes the other verbs but answers 405."""
    assert set(schema["paths"]["/v1/albums/"]) == {"get"}
    assert set(schema["paths"]["/v1/albums/{uuid}/"]) == {"get", "delete"}


def test_both_authentication_schemes_are_declared(schema):
    schemes = schema["components"]["securitySchemes"]
    assert schemes["googleIdToken"]["scheme"] == "bearer"
    assert (schemes["apiKey"]["in"], schemes["apiKey"]["name"]) == ("header", "X-API-Key")


def test_schema_route_is_public_and_serves_the_api(client):
    response = client.get("/schema/")
    assert response.status_code == 200
    assert yaml.safe_load(response.content) == committed_schema()


def test_schema_is_generated_once_per_process(client):
    client.get("/schema/")
    first = CachedSchemaView._schema
    client.get("/schema/")
    assert first is not None
    assert CachedSchemaView._schema is first


def test_genre_operations_have_typed_responses(schema):
    paths = schema["paths"]
    assert "patch" not in paths["/v1/genres/{uuid}/"]
    assert "202" in paths["/v1/genres/graph/import-runs/"]["post"]["responses"]
    assert "409" in paths["/v1/genres/graph/import-runs/"]["post"]["responses"]
    for path in ("/v1/genres/graph/", "/v1/genres/{uuid}/merge-overview/"):
        assert paths[path], path
    legacy = ("/v1/genres/tree/import/", "/v1/genres/selection-tree/", "/v1/tags/tree/", "/v1/tags/tree/import/")
    assert not set(legacy) & set(paths)
    assert "GenreTree" not in schema["components"]["schemas"]
    assert _ok_body(schema, "/v1/genres/tree/")["$ref"].endswith("/SelectionTree")
    assert not [path for path in paths if "/trees/" in path or path.endswith("/secondary-parents/")]
    tree_params = {p["name"] for p in paths["/v1/genre-playlists/tree/"]["get"]["parameters"]}
    assert "tree_name" in tree_params


def test_graph_revision_is_a_public_required_nullable_uuid(schema):
    path = "/v1/genres/graph/revision/"
    assert {} in schema["paths"][path]["get"]["security"]
    component = _ok_body(schema, path)["$ref"].rsplit("/", 1)[-1]
    response = schema["components"]["schemas"][component]
    assert response["required"] == ["revision"]
    assert wire_validator(schema, response).is_valid({"revision": None})


def test_library_viewsets_generate_without_errors():
    GENERATOR_STATS.reset()
    with GENERATOR_STATS.silence():
        SchemaGenerator().get_schema(request=None, public=True)
    views = (
        "SongViewSet",
        "ArtistViewSet",
        "AlbumViewSet",
        "RegionMapViewSet",
        "TagViewSet",
        "PlaylistViewSet",
        "ManualPlaylistViewSet",
        "CriteriaPlaylistViewSet",
        "TagPlaylistViewSet",
        "GenrePlaylistViewSet",
        "Curation",
    )
    errors = [message for message in GENERATOR_STATS._error_cache if any(f"[{view}" in message for view in views)]
    GENERATOR_STATS.reset()
    assert errors == []


@pytest.mark.parametrize(
    "runs", ["/v1/library/songs/songs/import-runs/", "/v1/artists/import-runs/", "/v1/regions/map/import-runs/"]
)
def test_import_run_protocol_is_typed(schema, runs):
    paths = schema["paths"]
    create = paths[runs]["post"]
    assert set(create["responses"]) == {"201"}
    created = create["responses"]["201"]["content"]["application/json"]["schema"]["$ref"]
    assert created.endswith("/ImportRunCreated")
    part = paths[f"{runs}{{run_id}}/parts/{{part}}/"]["put"]
    assert "application/x-ndjson" in part["requestBody"]["content"]
    parameters = {p["name"]: p["schema"]["type"] for p in part["parameters"]}
    expected = {"run_id": "integer", "part": "integer"}
    if runs == "/v1/artists/import-runs/":
        expected["X-Pipeline-Run-Request"] = "string"
    assert parameters == expected
    deletions = f"{runs}{{run_id}}/deletions/"
    if runs == "/v1/regions/map/import-runs/":
        assert deletions not in paths
    else:
        assert set(paths[deletions]["put"]["responses"]) == {"200"}
    assert set(paths[f"{runs}{{run_id}}/commit/"]["post"]["responses"]) == {"202"}


def test_region_map_import_run_accepts_only_full_mode(schema):
    create = schema["paths"]["/v1/regions/map/import-runs/"]["post"]
    request = create["requestBody"]["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[-1]
    mode = schema["components"]["schemas"][request]["properties"]["mode"]
    ref = mode.get("$ref") or mode["allOf"][0]["$ref"]
    assert schema["components"]["schemas"][ref.rsplit("/", 1)[-1]]["enum"] == ["full"]


def test_song_ndjson_regional_policy_requires_a_video_and_valid_countries(schema):
    path = "/v1/library/songs/songs/import-runs/{run_id}/parts/{part}/"
    media = schema["paths"][path]["put"]["requestBody"]["content"]["application/x-ndjson"]
    validator = wire_validator(schema, media["x-ndjson-item-schema"])
    song = {
        "musicbrainz_recording_id": "b3dea94e-671d-4256-99fa-a19422415b7a",
        "title": "Example",
        "artist": "Example artist",
        "first_release_year": None,
    }
    validator.validate(song)
    policy = {"mode": "allowed", "countries": ["FR"]}
    assert not validator.is_valid({**song, "youtube_region_restriction": policy})
    song["youtube_video_id"] = "example"
    validator.validate({**song, "youtube_region_restriction": policy})
    assert not validator.is_valid({**song, "youtube_region_restriction": {**policy, "mode": "unrestricted"}})
    for invalid in ("XX", "FR\n"):
        assert not validator.is_valid({**song, "youtube_region_restriction": {**policy, "countries": [invalid]}})


def test_artist_ndjson_allows_older_rows_without_optional_fields(schema):
    path = "/v1/artists/import-runs/{run_id}/parts/{part}/"
    media = schema["paths"][path]["put"]["requestBody"]["content"]["application/x-ndjson"]
    validator = wire_validator(schema, media["x-ndjson-item-schema"])
    artist = {
        "musicbrainz_artist_id": "b3dea94e-671d-4256-99fa-a19422415b7a",
        "name": "Example",
        "ended": False,
        "members": [],
        "links": [],
        "release_groups": [],
    }
    validator.validate(artist)
    assert not validator.is_valid({key: val for key, val in artist.items() if key != "ended"})
    assert not wire_validator(schema, component_ref("ArtistImportRow")).is_valid(artist)


def test_song_import_run_declares_its_reviewed_revisions(schema):
    create = schema["paths"]["/v1/library/songs/songs/import-runs/"]["post"]
    request = create["requestBody"]["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[-1]
    body = schema["components"]["schemas"][request]
    assert set(body["required"]) == {"graphRevision", "membershipRevision", "expectedParts"}
    assert "/v1/library/songs/songs/import-runs/{run_id}/assignments/parts/{part}/" in schema["paths"]


def test_song_list_documents_the_optional_total_envelope(schema):
    operation = schema["paths"]["/v1/library/songs/"]["get"]
    assert {"with_total", "pagination", "cursor", "page", "page_size"} <= {p["name"] for p in operation["parameters"]}
    envelope = schema["components"]["schemas"][_ok_body(schema, "/v1/library/songs/")["$ref"].rsplit("/", 1)[-1]]
    properties = envelope["properties"]
    assert set(properties) == {"overallTotal", "next", "previous", "results", "page", "pageSize", "totalPages"}
    for key in ("overallTotal", "page", "next", "previous", "totalPages"):
        assert key in envelope["required"]
        assert wire_validator(schema, properties[key]).is_valid(None)


def test_song_curation_operations_are_typed(schema):
    paths = schema["paths"]
    patch = paths["/v1/library/songs/{uuid}/"]["patch"]
    assert patch["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith("/PatchedSongYoutubePatch")
    assert _ok_body(schema, "/v1/library/songs/{uuid}/", "patch")["$ref"].endswith("/SongFull")
    assign = _ok_body(schema, "/v1/library/songs/assign-genre/", "post")["$ref"].rsplit("/", 1)[-1]
    assert set(schema["components"]["schemas"][assign]["properties"]) == {"previous", "undoToken", "warning"}
    assert set(paths["/v1/library/songs/assign-genre/undo/"]["post"]["responses"]) == {"204"}
    assert set(paths["/v1/library/songs/{uuid}/"]["delete"]["responses"]) == {"204"}


@pytest.mark.parametrize(
    "path",
    [
        "/v1/playlists/{uuid}/tracks/",
        "/v1/manual-playlists/{uuid}/tracks/",
        "/v1/tag-playlists/{uuid}/tracks/",
        "/v1/genre-playlists/{uuid}/tracks/",
    ],
)
def test_playlist_tracks_document_only_the_parameters_they_read(schema, path):
    """The tracks action never calls `filter_queryset`: the viewset's filterset parameters do not apply."""
    operation = schema["paths"][path]["get"]
    names = {p["name"] for p in operation["parameters"]}
    assert {"from", "page", "page_size"} <= names
    assert not names & {"ordering", "created_on", "name", "parent"}
    assert "Mix into" not in operation["description"]


def test_tag_destroy_and_overview_are_typed(schema):
    assert set(schema["paths"]["/v1/tags/{uuid}/"]["delete"]["responses"]) == {"204"}
    assert _ok_body(schema, "/v1/tags/{uuid}/overview/")["$ref"].endswith("/CriteriaOverview")


def test_genre_destroy_documents_its_refusal(schema):
    assert set(schema["paths"]["/v1/genres/{uuid}/"]["delete"]["responses"]) == {"204", "400"}


@pytest.mark.parametrize(
    ("path", "page"),
    [
        ("/v1/curation/{list_name}/entries/", "CurationEntriesPage"),
        ("/v1/curation/edges/", "CurationEdgesPage"),
        ("/v1/curation/history/", "CurationHistoryPage"),
    ],
)
def test_paginated_curation_views_document_the_real_envelope(schema, path, page):
    assert _ok_body(schema, path)["$ref"].endswith(f"/{page}")
    properties = schema["components"]["schemas"][page]["properties"]
    assert set(properties) == {
        "overallTotal",
        "next",
        "previous",
        "results",
        "page",
        "pageSize",
        "totalPages",
        "labels",
    }
    names = {p["name"] for p in schema["paths"][path]["get"]["parameters"]}
    assert {"page", "page_size"} <= names


def test_source_differences_page_documents_its_report(schema):
    path = "/v1/curation/source-differences/"
    assert _ok_body(schema, path)["$ref"].endswith("/SourceDifferencesPage")
    properties = schema["components"]["schemas"]["SourceDifferencesPage"]["properties"]
    assert set(properties) == {
        "overallTotal",
        "next",
        "previous",
        "results",
        "page",
        "pageSize",
        "totalPages",
        "report",
    }
    names = {p["name"] for p in schema["paths"][path]["get"]["parameters"]}
    assert {"object_type", "field", "source", "page", "page_size"} <= names


def test_curation_rows_keep_their_snake_case_columns(schema):
    """The renderer skips the `row` subtree, so the schema declares it as a free-form object."""
    row = schema["components"]["schemas"]["CurationRule"]["properties"]["row"]
    assert row["type"] == "object"
    assert "properties" not in row


def test_curation_list_and_detail_operations_have_distinct_ids(schema):
    paths = schema["paths"]
    ids = [
        paths["/v1/curation/{list_name}/entries/"]["get"]["operationId"],
        paths["/v1/curation/{list_name}/entries/{uuid}/"]["get"]["operationId"],
        paths["/v1/curation/edges/"]["get"]["operationId"],
        paths["/v1/curation/edges/{uuid}/"]["get"]["operationId"],
    ]
    assert len(set(ids)) == 4


def test_curation_export_stays_snake_case(schema):
    """The export renders with `JSONRenderer`: its keys are the pipeline's snake_case columns."""
    body = schema["components"]["schemas"][_ref(_ok_body(schema, "/v1/curation/export/"))]
    assert {"exported_on", "genre_alias", "edges"} <= set(body["properties"])
    assert "exportedOn" not in body["properties"]
    assert "genre_alias_version" not in body["properties"]
    assert "target_item_id" in body["properties"]["genre_alias"]["items"]["required"]
    assert "409" in schema["paths"]["/v1/curation/export/"]["get"]["responses"]


def test_genre_alias_targets_document_the_unpublished_case(schema):
    assert "503" in schema["paths"]["/v1/curation/genre-alias-targets/"]["get"]["responses"]


def _ref(body: dict) -> str:
    return body["$ref"].rsplit("/", 1)[-1]


def test_health_documents_both_outcomes_with_one_typed_body(schema):
    responses = schema["paths"]["/health/"]["get"]["responses"]
    assert set(responses) == {"200", "503"}
    assert {_ref(r["content"]["application/json"]["schema"]) for r in responses.values()} == {"Health"}


@pytest.mark.parametrize(("path", "name"), [("/v1/auth/me/", "AuthMe"), ("/v1/playback/context/", "PlaybackContext")])
def test_auth_me_and_playback_have_typed_bodies(schema, path, name):
    assert _ref(_ok_body(schema, path)) == name


def test_import_run_list_is_the_paginated_envelope_with_a_kind_filter(schema):
    operation = schema["paths"]["/v1/pipeline/imports/"]["get"]
    assert _ref(_ok_body(schema, "/v1/pipeline/imports/")) == "ImportRunPage"
    kind = next(p for p in operation["parameters"] if p["name"] == "kind")
    assert "songs" in kind["schema"]["enum"]
    page = schema["components"]["schemas"]["ImportRunPage"]
    assert {"results", "overallTotal", "totalPages"} <= set(page["properties"])


def test_pipeline_run_outcomes_are_documented(schema):
    paths = schema["paths"]
    assert set(paths["/v1/pipeline/runs/claim/"]["post"]["responses"]) == {"200", "204"}
    assert set(paths["/v1/pipeline/runs/latest/"]["get"]["responses"]) == {"200", "204"}
    assert "409" in paths["/v1/pipeline/runs/"]["post"]["responses"]
    assert "409" in paths["/v1/pipeline/runs/{uuid}/cancel/"]["post"]["responses"]
    assert _ref(_ok_body(schema, "/v1/pipeline/runs/")) == "PipelineRunPage"


def test_play_post_content_is_a_uuid(schema):
    content = schema["components"]["schemas"]["PlayPost"]["properties"]["content"]
    assert content["type"] == "string"
    assert content["format"] == "uuid"


def test_whole_api_generates_without_warnings_or_errors():
    GENERATOR_STATS.reset()
    with GENERATOR_STATS.silence():
        SchemaGenerator().get_schema(request=None, public=True)
    errors = list(GENERATOR_STATS._error_cache)
    warnings = list(GENERATOR_STATS._warn_cache)
    GENERATOR_STATS.reset()
    assert errors == warnings == []


def test_latest_import_runs_document_every_kind_and_runs_are_nullable(schema):
    latest = schema["components"]["schemas"]["ImportRunLatest"]["properties"]
    assert set(latest) == set(camelize({kind.value: 0 for kind in ImportRun.Kind}))
    run = schema["components"]["schemas"]["ImportRun"]
    assert "skippedCount" in run["required"]
    assert wire_validator(schema, run["properties"]["skippedCount"]).is_valid(None)
    assert wire_validator(schema, latest["artists"]).is_valid(None)


def test_document_is_openapi_31_and_all_references_resolve_offline(schema):
    assert schema["openapi"] == "3.1.0"
    validate_schema(schema)
    uri = "urn:grow:openapi"
    resolver = Registry().with_resource(uri, Resource(schema, DRAFT202012)).resolver(uri)

    def check(value):
        if isinstance(value, dict):
            if "$ref" in value:
                ref = value["$ref"]
                assert ref.startswith("#/")
                resolver.lookup(ref)
            for child in value.values():
                check(child)
        elif isinstance(value, list):
            for child in value:
                check(child)

    check(schema)


@pytest.mark.parametrize("name", ["region-map-index", "region-map-genres", "region-map-attachable"])
def test_django_region_map_routes_are_public_and_resolve(schema, name):
    path = reverse(name)
    assert resolve(path).url_name == name
    operation = schema["paths"][path]["get"]
    assert operation["operationId"] == name.replace("-", "_")
    assert operation["security"] == []
    responses = operation["responses"]
    assert "application/json" in responses["200"]["content"]
    assert "application/json" in responses["404"]["content"]
    if name == "region-map-attachable":
        assert set(responses) == {"200", "404"}
    else:
        assert responses["200"]["headers"]["ETag"]["required"]
        assert "content" not in responses["304"]


def test_genealogy_import_and_read_use_the_same_json_contract(schema):
    create = schema["paths"]["/v1/genealogy/import/"]["post"]
    assert create["requestBody"]["required"]
    assert create["requestBody"]["content"] == {"application/json": {"schema": component_ref("Genealogy")}}
    assert set(create["responses"]) == {"200", "201"}
    assert create["responses"]["200"]["content"] == create["responses"]["201"]["content"]
    read = schema["paths"]["/v1/genealogy/"]["get"]
    assert set(read["responses"]) == {"200", "304", "404"}
    assert _ok_body(schema, "/v1/genealogy/") == component_ref("Genealogy")
    assert "content" not in read["responses"]["304"]


@pytest.mark.parametrize(
    ("name", "key", "wrong_case", "wrong_type"),
    [
        ("genealogy", "traditionLinks", "tradition_links", {}),
        ("region_map", "tileset", "tileSet", 123),
        ("curation_export", "exported_on", "exportedOn", []),
        ("source_differences", "objectType", "object_type", 1),
    ],
)
def test_embedded_contract_matches_package_on_positive_and_negative_examples(schema, name, key, wrong_case, wrong_type):
    sample = wire_fixture(name.replace("_", "-"))
    validator = wire_validator(schema, component_ref(GROW_DOCUMENTS[name]))
    assert first_error(name, sample) is None
    validator.validate(sample)
    missing = {k: value for k, value in sample.items() if k != key}
    for invalid in (
        missing,
        {**missing, wrong_case: sample[key]},
        {**sample, key: wrong_type},
        {**sample, "unexpected": True},
    ):
        assert first_error(name, invalid) is not None
        assert not validator.is_valid(invalid)


def test_region_bbox_rejects_invalid_nested_types_and_tuple_positions(schema):
    sample = wire_fixture("region-map")
    validator = wire_validator(schema, component_ref("RegionMap"))
    for invalid in ([0, 91, 1, 1], [0, 0, 1], [False, 0, 1, 1], [0, 0, 1, 1, 2]):
        changed = deepcopy(sample)
        changed["regions"][0]["bbox"] = invalid
        assert first_error("region_map", changed) is not None
        assert not validator.is_valid(changed)


def test_graph_input_and_response_embed_graph_with_distinct_mapping_nullability(schema):
    components = schema["components"]["schemas"]
    for name in ("GraphImportInput", "ReferenceGraph"):
        component = components[name]
        graph = component["properties"]["graph"]
        if name == "GraphImportInput":
            assert _ref(graph.get("allOf", [graph])[0]) == "GenreGraph"
        else:
            assert [_ref(option) for option in graph["oneOf"]] == ["GenreGraph", "LegacyGenreGraph"]
        assert "graph" in component["required"]
        mapping = wire_validator(schema, component["properties"]["mapping"])
        assert mapping.is_valid({"LOCAL:opaque-key": None}) == (name == "GraphImportInput")
    assert "expectedRevision" in components["GraphImportInput"]["required"]


@pytest.mark.parametrize("keyword", ["dependencies", "$anchor", "unsupported"])
def test_adaptation_refuses_unsupported_draft_7_keywords(keyword):
    with pytest.raises(ValueError, match="unsupported keywords"):
        adapt_document("Example", {"$schema": "http://json-schema.org/draft-07/schema#", keyword: {}})


@pytest.mark.parametrize("ref", ["#/definitions/missing", "https://example.invalid/schema"])
def test_adaptation_refuses_unresolved_references(ref):
    with pytest.raises(ValueError, match="unsupported reference"):
        adapt_document("Example", {"$schema": "http://json-schema.org/draft-07/schema#", "$ref": ref})


@pytest.mark.parametrize("with_mapping", [False, True])
def test_adaptation_keeps_discriminator_and_rewrites_its_mapping(with_mapping):
    discriminator = {"propertyName": "kind"}
    if with_mapping:
        discriminator["mapping"] = {"a": "#/definitions/A", "b": "#/definitions/B"}
    source = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "oneOf": [{"$ref": "#/definitions/A"}, {"$ref": "#/definitions/B"}],
        "discriminator": discriminator,
        "definitions": {"A": {"type": "object"}, "B": {"type": "object"}},
    }
    root = adapt_document("Example", source)["Example"]
    assert [item["$ref"] for item in root["oneOf"]] == [
        component_ref("Example_A")["$ref"],
        component_ref("Example_B")["$ref"],
    ]
    expected = {"propertyName": "kind"}
    if with_mapping:
        expected["mapping"] = {"a": component_ref("Example_A")["$ref"], "b": component_ref("Example_B")["$ref"]}
    assert root["discriminator"] == expected
    assert source["discriminator"] == discriminator


def test_adaptation_refuses_unresolved_discriminator_mapping():
    with pytest.raises(ValueError, match="unsupported reference"):
        adapt_document(
            "Example",
            {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "discriminator": {"propertyName": "kind", "mapping": {"a": "#/definitions/missing"}},
            },
        )


@pytest.mark.parametrize("discriminator", ["kind", {"propertyName": "kind", "mapping": ["a"]}])
def test_adaptation_refuses_malformed_discriminator(discriminator):
    with pytest.raises(ValueError, match="unsupported discriminator"):
        adapt_document(
            "Example", {"$schema": "http://json-schema.org/draft-07/schema#", "discriminator": discriminator}
        )


@pytest.mark.parametrize(
    ("path", "method", "status", "component"),
    [
        ("/v1/genres/", "post", "201", "GenreDetailed"),
        ("/v1/genres/{uuid}/", "put", "200", "GenreDetailed"),
        ("/v1/tags/", "post", "201", "CriteriaDetailed"),
        ("/v1/tags/{uuid}/", "put", "200", "CriteriaDetailed"),
        ("/v1/tags/{uuid}/", "patch", "200", "CriteriaDetailed"),
        ("/v1/manual-playlists/", "post", "201", "ManualPlaylistDetailed"),
    ],
)
def test_write_operations_answer_with_the_detailed_schema(schema, path, method, status, component):
    response = schema["paths"][path][method]["responses"][status]["content"]["application/json"]["schema"]
    assert response["$ref"].endswith(f"/{component}")


def test_write_responses_never_reuse_the_request_schema(schema):
    for path, item in schema["paths"].items():
        for method in ("post", "put", "patch"):
            operation = item.get(method)
            if operation is None or "requestBody" not in operation:
                continue
            request = operation["requestBody"]["content"].get("application/json", {}).get("schema", {}).get("$ref")
            for code, response in operation["responses"].items():
                body = response.get("content", {}).get("application/json", {}).get("schema", {}).get("$ref")
                if request and code in {"200", "201"}:
                    assert body != request, f"{method.upper()} {path} answers with its request schema {request}"


_SUMMARY_FIELDS = {"tracksCount", "genreOnlyTracksCount", "genreAndSubgenresTracksCount", "catalogue"}


@pytest.mark.parametrize(
    ("component", "declared"),
    [
        ("GenrePlaylistTreeRow", True),
        ("GenrePlaylistSimple", True),
        ("GenrePlaylistDetailed", True),
        ("CriteriaPlaylistSimple", False),
        ("CriteriaPlaylistDetailed", False),
    ],
)
def test_genre_playlist_summaries_are_declared(schema, component, declared):
    components = schema["components"]["schemas"]
    body = components[component]
    present = set(body["properties"]) & _SUMMARY_FIELDS
    if declared:
        assert present >= _SUMMARY_FIELDS
        assert set(body["required"]) >= _SUMMARY_FIELDS
    else:
        assert present <= {"tracksCount"}


def test_graph_roots_are_public_with_a_closed_role(schema):
    path = "/v1/genres/graph/roots/"
    operation = schema["paths"][path]["get"]
    assert {} in operation["security"]
    assert "400" in operation["responses"]
    assert schema["components"]["schemas"]["GenreRootRoleEnum"]["enum"] == ["global", "world"]
    assert "admin" in schema["components"]["schemas"]["RoleEnum"]["enum"]


def test_reference_operations_are_typed(schema):
    paths = {path: operations for path, operations in schema["paths"].items() if "/reference/" in path}

    def response(path, method, code="200"):
        return paths[path][method]["responses"][code]["content"]["application/json"]["schema"]["$ref"].split("/")[-1]

    changeset = "/v1/reference/changesets/{uuid}/"
    assert response(changeset, "get") == "ChangesetDetail"
    assert response(f"{changeset}export/", "get") == "ReferenceChangeset"
    assert response("/v1/reference/editions/{kind}/{number}/export/", "get") == "ReferenceEdition"
    assert response(f"{changeset}publish/", "post", "409") == "ReferenceError"
    assert paths[changeset]["put"]["requestBody"]["required"] is True
    assert {"contentSha256", "revisions"} <= set(schema["components"]["schemas"]["ChangesetDetail"]["properties"])
