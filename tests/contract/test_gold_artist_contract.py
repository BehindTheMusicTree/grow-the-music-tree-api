"""Gold artist export: grow's JSON Schema and the hand-written per-row checks of the import must not drift.

The import validates millions of rows with `_row` (fast), so the schema is not run at import time; these tests keep the
two in step instead: a sample covering every schema property passes both, each constraint's violation fails both, and the
enums and length limits match the models and settings.
"""

import copy
import json

import pytest
from django.conf import settings
from jsonschema import Draft202012Validator
from rest_framework.exceptions import ValidationError
from the_music_tree_grow_contracts import load_schema

from grow.artist.bulk_import.part_loader import _row
from grow.model.artist.Artist import Artist
from grow.model.artist_link.ArtistLink import ArtistLink
from grow.model.artist_place.Relationship import RELATIONSHIPS_BY_SOURCE, Relationship
from grow.model.artist_place.Source import Source
from tests.utils.json_schema import keys_used, property_names
from tests.utils.openapi import committed_schema, wire_validator

MBID = "0383dadf-2a4e-4d10-a46a-e9e041da8eb3"
OTHER_MBID = "5b11f4ce-a62d-471e-81fc-a69a8278c7da"
IMAGE = {
    "url": "https://upload.wikimedia.org/wikipedia/commons/a/a1/Example.jpg",
    "page_url": "https://commons.wikimedia.org/wiki/File:Example.jpg",
    "author": "Jane Doe",
    "license": "CC BY-SA 4.0",
    "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
}
SAMPLE = {
    "musicbrainz_artist_id": MBID,
    "name": "Contract Band",
    "type": "group",
    "country": "FR",
    "begin_year": 1990,
    "end_year": 2005,
    "ended": True,
    "disambiguation": "the contract one",
    "aliases": ["The Contracts"],
    "members": [
        {"musicbrainz_artist_id": OTHER_MBID, "begin_year": 1990, "end_year": None, "ended": False, "roles": ["vocals"]}
    ],
    "links": [{"kind": "official", "url": "https://example.com/band"}],
    "release_groups": [
        {
            "musicbrainz_release_group_id": OTHER_MBID,
            "title": "First Record",
            "primary_type": "Album",
            "secondary_types": ["Live"],
            "first_release_year": 1995,
        }
    ],
    "image": IMAGE,
    "origin": {
        "name": "Paris",
        "musicbrainz_area_id": OTHER_MBID,
        "kind": "City",
        "source": "begin_area",
        "wikidata_id": "Q90",
        "longitude": 2.35,
        "latitude": 48.85,
        "region_id": "FR",
    },
    "places": [
        {
            "relationship": "birth",
            "source": "musicbrainz",
            "name": "Paris",
            "musicbrainz_area_id": OTHER_MBID,
            "kind": "city",
            "wikidata_id": "Q90",
            "longitude": 2.35,
            "latitude": 48.85,
            "region_id": "FR",
        },
        {
            "relationship": "work",
            "source": "wikidata",
            "name": None,
            "musicbrainz_area_id": None,
            "kind": None,
            "wikidata_id": "Q84",
            "longitude": None,
            "latitude": None,
            "region_id": None,
        },
    ],
}


def _accepted_by_row(artist: dict) -> bool:
    try:
        _row(1, json.dumps(artist).encode())
    except ValidationError:
        return False
    return True


def _valid_for_schema(artist: dict) -> bool:
    return Draft202012Validator(load_schema("artist")).is_valid(artist)


def test_artist_part_media_schema_matches_the_row_loader():
    document = committed_schema()
    path = "/v1/artists/import-runs/{run_id}/parts/{part}/"
    media = document["paths"][path]["put"]["requestBody"]["content"]["application/x-ndjson"]
    validator = wire_validator(document, media["x-ndjson-item-schema"])
    invalid = {**SAMPLE, "name": None}
    assert _accepted_by_row(SAMPLE) and validator.is_valid(SAMPLE)
    assert not _accepted_by_row(invalid) and not validator.is_valid(invalid)
    old_origin = {**SAMPLE, "origin": {**SAMPLE["origin"], "musicbrainz_area_id": None}}
    assert _accepted_by_row(old_origin) and validator.is_valid(old_origin)
    assert not _valid_for_schema(old_origin)


def _mutated(path: tuple, value) -> dict:
    artist = copy.deepcopy(SAMPLE)
    target = artist
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value
    return artist


VIOLATIONS = {
    "bad mbid": _mutated(("musicbrainz_artist_id",), "not-a-uuid"),
    "empty name": _mutated(("name",), ""),
    "name too long": _mutated(("name",), "x" * (settings.ARTIST_NAME_LEN_MAX + 1)),
    "unknown type": _mutated(("type",), "robot"),
    "country lowercase": _mutated(("country",), "fr"),
    "country length": _mutated(("country",), "FRA"),
    "year too high": _mutated(("begin_year",), 32768),
    "year too low": _mutated(("end_year",), -32769),
    "ended not boolean": _mutated(("ended",), "yes"),
    "empty disambiguation": _mutated(("disambiguation",), ""),
    "disambiguation too long": _mutated(("disambiguation",), "x" * (settings.ARTIST_NAME_LEN_MAX + 1)),
    "empty alias": _mutated(("aliases",), [""]),
    "member bad mbid": _mutated(("members", 0, "musicbrainz_artist_id"), "nope"),
    "member roles not strings": _mutated(("members", 0, "roles"), [1]),
    "unknown link kind": _mutated(("links", 0, "kind"), "myspace"),
    "link not http": _mutated(("links", 0, "url"), "ftp://example.com"),
    "release group bad mbid": _mutated(("release_groups", 0, "musicbrainz_release_group_id"), "nope"),
    "release group empty title": _mutated(("release_groups", 0, "title"), ""),
    "release group title too long": _mutated(("release_groups", 0, "title"), "x" * (settings.ALBUM_NAME_LEN_MAX + 1)),
    "release year not four digits": _mutated(("release_groups", 0, "first_release_year"), 999),
    "image not https": _mutated(("image", "url"), "http://example.com/a.jpg"),
    "origin unknown source": _mutated(("origin", "source"), "birthplace"),
    "origin bad qid": _mutated(("origin", "wikidata_id"), "Q0"),
    "origin longitude out of range": _mutated(("origin", "longitude"), 181),
    "origin latitude out of range": _mutated(("origin", "latitude"), -91),
    "origin region id too long": _mutated(("origin", "region_id"), "x" * 65),
    "place unknown source": _mutated(("places", 0, "source"), "discogs"),
    "musicbrainz place with a wikidata relationship": _mutated(("places", 0, "relationship"), "work"),
    "wikidata place with a musicbrainz relationship": _mutated(("places", 1, "relationship"), "base"),
    "musicbrainz place without area": _mutated(("places", 0, "musicbrainz_area_id"), None),
    "wikidata place with an area": _mutated(("places", 1, "musicbrainz_area_id"), OTHER_MBID),
    "wikidata place without item": _mutated(("places", 1, "wikidata_id"), None),
    "musicbrainz place without name": _mutated(("places", 0, "name"), None),
    "place bad qid": _mutated(("places", 1, "wikidata_id"), "Q0"),
    "place longitude out of range": _mutated(("places", 0, "longitude"), 181),
    "place latitude out of range": _mutated(("places", 0, "latitude"), -91),
    "place region id too long": _mutated(("places", 0, "region_id"), "x" * 65),
    "places not a list": _mutated(("places",), None),
    "place source not a string": _mutated(("places", 0, "source"), []),
    "place relationship not a string": _mutated(("places", 0, "relationship"), {}),
    "place longitude without latitude": _mutated(("places", 0, "latitude"), None),
    "place latitude without longitude": _mutated(("places", 0, "longitude"), None),
    "wikidata place latitude without longitude": _mutated(("places", 1, "latitude"), 1.0),
}


def test_sample_is_accepted_by_schema_and_import():
    assert _valid_for_schema(SAMPLE)
    assert _accepted_by_row(SAMPLE)


def test_a_line_without_places_is_accepted_by_the_import():
    assert _accepted_by_row({key: value for key, value in SAMPLE.items() if key != "places"})


def test_a_wikidata_place_without_area_key_is_accepted_and_a_musicbrainz_one_refused():
    wikidata_place = SAMPLE["places"][1]
    without_key = {key: value for key, value in wikidata_place.items() if key != "musicbrainz_area_id"}
    assert _accepted_by_row({**SAMPLE, "places": [SAMPLE["places"][0], without_key]})
    musicbrainz_without_key = {key: value for key, value in SAMPLE["places"][0].items() if key != "musicbrainz_area_id"}
    assert not _accepted_by_row({**SAMPLE, "places": [musicbrainz_without_key]})


def test_sample_covers_every_schema_property():
    declared, used = property_names(load_schema("artist")), keys_used(SAMPLE)

    assert declared == used, {"unused": declared - used, "unknown": used - declared}


@pytest.mark.parametrize("name", VIOLATIONS)
def test_violation_is_rejected_by_schema_and_import(name):
    assert not _valid_for_schema(VIOLATIONS[name])
    assert not _accepted_by_row(VIOLATIONS[name])


# The import tolerates the other required keys missing (parts exported before they existed): it only states what it needs.
REQUIRED_BY_IMPORT = ("musicbrainz_artist_id", "name", "ended", "members", "links", "release_groups")


@pytest.mark.parametrize("key", REQUIRED_BY_IMPORT)
def test_key_required_by_the_import_is_required_by_the_schema(key):
    artist = {k: v for k, v in SAMPLE.items() if k != key}

    assert key in load_schema("artist")["required"]
    assert not _valid_for_schema(artist)
    assert not _accepted_by_row(artist)


def test_enums_match_the_models():
    schema = load_schema("artist")
    properties = schema["properties"]
    link_kinds = set(properties["links"]["items"]["properties"]["kind"]["enum"])
    origin_sources = set(properties["origin"]["properties"]["source"]["enum"])

    assert set(properties["type"]["enum"]) - {None} == set(Artist.Type.values)
    assert link_kinds == set(ArtistLink.Kind.values)
    assert origin_sources == set(Artist.OriginSource.values)
    place_variants = {
        variant["properties"]["source"]["const"]: set(variant["properties"]["relationship"]["enum"])
        for variant in properties["places"]["items"]["oneOf"]
    }
    assert place_variants == {source: set(values) for source, values in RELATIONSHIPS_BY_SOURCE.items()}
    assert set(place_variants) == set(Source.values)
    assert set().union(*place_variants.values()) == set(Relationship.values)


def test_a_repeated_place_is_refused_by_the_import_only():
    # JSON Schema cannot express identity by source, relationship and place id.
    artist = {**SAMPLE, "places": [SAMPLE["places"][0], {**SAMPLE["places"][0], "name": "Other"}]}

    assert _valid_for_schema(artist)
    assert not _accepted_by_row(artist)


def test_length_limits_match_settings():
    properties = load_schema("artist")["properties"]
    release_group = properties["release_groups"]["items"]["properties"]

    assert properties["name"]["maxLength"] == settings.ARTIST_NAME_LEN_MAX
    assert properties["disambiguation"]["maxLength"] == settings.ARTIST_NAME_LEN_MAX
    assert release_group["title"]["maxLength"] == settings.ALBUM_NAME_LEN_MAX
