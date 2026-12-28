"""Fake domains and a seeded R12 / G58 reference for the engine tests."""

import gzip

from grow.reference import content, domains
from grow.reference.domains import Domain, EditionKind, Problem
from grow.reference.models import (
    Changeset,
    GenreEdition,
    ReferenceContent,
    ReferenceOwnership,
    ReferenceState,
    RegionEdition,
)

PLACE = "fake_place"
GENRE = "fake_genre"

Q1 = {"status": "active", "end": 1919}
Q2 = {"status": "active", "end": None}
G1 = {"status": "active", "places": ["Q1"]}
REGION_LICENSES = [
    {"credit": "Fake places", "license": "CC0-1.0", "licenseUrl": None, "sourceUrl": None, "citation": None}
]
GENRE_LICENSES = [
    {"credit": "Fake genres", "license": "CC0-1.0", "licenseUrl": None, "sourceUrl": None, "citation": None}
]


def validate_genres(reference, validated):
    places = reference.region.get(PLACE, {}) if reference.region else {}
    cited: dict[str, list[str]] = {}
    for genre_id, genre in sorted(reference.genre.get(GENRE, {}).items()):
        if genre["status"] != "active":
            continue
        for place_id in genre["places"]:
            if places.get(place_id, {}).get("status") != "active":
                cited.setdefault(place_id, []).append(genre_id)
    return [Problem("place_cited_by_genre", PLACE, place, {"genres": genres}) for place, genres in cited.items()]


def make_domains(*, project=None, needs_gate=False):
    project = project or (lambda before, after, touched: None)
    return (
        Domain(
            name="places",
            kind=EditionKind.REGION,
            object_types=frozenset({PLACE}),
            needs_catalogue_gate=needs_gate,
            validate=lambda reference, validated: [],
            check_stored=lambda before, after, touched: [],
            project=project,
            count_songs=lambda before, after, touched: 0,
        ),
        Domain(
            name="genres",
            kind=EditionKind.GENRE,
            object_types=frozenset({GENRE}),
            needs_catalogue_gate=needs_gate,
            validate=validate_genres,
            check_stored=lambda before, after, touched: [],
            project=project,
            count_songs=lambda before, after, touched: 0,
        ),
    )


def register(monkeypatch, **kwargs):
    monkeypatch.setattr(domains, "DOMAINS", make_domains(**kwargs))
    monkeypatch.setattr(domains, "RULES_VERSIONS", {EditionKind.REGION: "r1", EditionKind.GENRE: "g1"})
    monkeypatch.setattr(domains, "LICENSES", {EditionKind.REGION: REGION_LICENSES, EditionKind.GENRE: GENRE_LICENSES})


def _stored(value):
    raw = content.canonical_bytes(value)
    return ReferenceContent.objects.get_or_create(
        sha256=content.digest(raw), defaults={"body": gzip.compress(raw, mtime=0), "size": len(raw)}
    )[0]


def seed(*, places="grow", genres="grow", region=None, genre=None):
    """The reference singletons (flushed by transactional tests) plus R12 and G58."""
    for domain, owner in (("places", places), ("genres", genres), ("tags", "pipeline")):
        ReferenceOwnership.objects.update_or_create(domain=domain, defaults={"owner": owner})
    region = region if region is not None else {PLACE: {"Q1": Q1, "Q2": Q2}}
    genre = genre if genre is not None else {GENRE: {"g1": G1}}
    first = Changeset.objects.create(reason="seed", origin="import", status="published")
    second = Changeset.objects.create(reason="seed", origin="import", status="published")
    r12 = RegionEdition.objects.create(
        number=12, changeset=first, content=_stored(region), rules_version="r1", licenses=REGION_LICENSES
    )
    g58 = GenreEdition.objects.create(
        number=58,
        changeset=second,
        content=_stored(genre),
        region_edition=r12,
        rules_version="g1",
        licenses=GENRE_LICENSES,
    )
    ReferenceState.objects.update_or_create(pk=1, defaults={"current_region": r12, "current_genre": g58})
    return r12, g58
