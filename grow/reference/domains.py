"""Registry of the object types the reference engine can publish.

Each domain (places, genres, tags) registers its types with its own step. Read `DOMAINS`,
`RULES_VERSIONS` and `LICENSES` through this module, so that tests can replace them.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from the_music_tree_grow_contracts import PLACE_REFERENCE_CREDITS

from grow.reference import place_tmt_ids, places

Content = Mapping[str, Mapping[str, dict]]
Touched = frozenset[tuple[str, str]]


class EditionKind(StrEnum):
    REGION = "region"
    GENRE = "genre"


@dataclass(frozen=True)
class Reference:
    """A candidate or current region and genre content pair."""

    region: Content | None
    genre: Content | None


@dataclass(frozen=True)
class Problem:
    code: str
    object_type: str
    object_id: str
    details: dict


@dataclass(frozen=True)
class Domain:
    name: str
    kind: EditionKind
    object_types: frozenset[str]
    # Whether publishing must hold the catalogue source gate, see `grow.genre_music.source_gate`.
    needs_catalogue_gate: bool
    # Pure check of the complete candidate content: (candidate, content already validated under the current rules).
    validate: Callable[[Reference, Reference], list[Problem]]
    # Checks a publication against the stored content it changes: (before, after, touched objects).
    check_stored: Callable[[Reference, Reference, Touched], list[Problem]]
    # Writes the typed projections: (before, after, touched objects).
    project: Callable[[Reference, Reference, Touched], None]
    count_songs: Callable[[Reference, Reference, Touched], int]


def _places_of(reference: Reference) -> Mapping[str, Mapping]:
    return reference.region.get(PLACE, {}) if reference.region else {}


def _validate_places(reference: Reference, validated: Reference) -> list[Problem]:
    found = places.validate(_places_of(reference), _places_of(validated))
    return [Problem(p.code, PLACE, p.place_id, p.details) for p in found]


def _check_stored_places(before: Reference, after: Reference, touched: Touched) -> list[Problem]:
    previous, current = _places_of(before), _places_of(after)
    changed_ids = {object_id for object_type, object_id in touched if object_type == PLACE}
    found = (
        places.lost_facts(previous, current, changed_ids)
        + places.cited_retirements(previous, current)
        + place_tmt_ids.changed(previous, current, changed_ids)
    )
    return [Problem(p.code, PLACE, p.place_id, p.details) for p in found]


PLACE = "place"
PLACES = Domain(
    name="places",
    kind=EditionKind.REGION,
    object_types=frozenset({PLACE}),
    needs_catalogue_gate=False,
    validate=_validate_places,
    check_stored=_check_stored_places,
    project=lambda before, after, touched: places.project_redirects(_places_of(after)),
    count_songs=lambda before, after, touched: 0,
)

DOMAINS: tuple[Domain, ...] = (PLACES,)
# Bump a version whenever a shape rule changes: stored values of the same version are not shape-checked again.
RULES_VERSIONS: dict[EditionKind, str] = {EditionKind.REGION: "places-4"}
# The credits of the sources behind each kind, in the shape of `region_map`'s credits. Stored on every edition.
# Credits of facts, not outlines: Wikidata, Natural Earth, OpenStreetMap and Glottolog.
LICENSES: dict[EditionKind, list[dict]] = {EditionKind.REGION: list(PLACE_REFERENCE_CREDITS)}
