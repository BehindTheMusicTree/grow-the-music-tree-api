"""Registry of the object types the reference engine can publish.

Empty in production: each domain (places, genres, tags) registers its types with its own step. Read `DOMAINS`,
`RULES_VERSIONS` and `LICENSES` through this module, so that tests can replace them.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum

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
    # Pure check of the complete candidate content.
    validate: Callable[[Reference], list[Problem]]
    # Writes the typed projections: (before, after, touched objects).
    project: Callable[[Reference, Reference, Touched], None]
    count_songs: Callable[[Reference, Reference, Touched], int]


DOMAINS: tuple[Domain, ...] = ()
RULES_VERSIONS: dict[EditionKind, str] = {}
# The credits of the sources behind each kind, in the shape of `region_map`'s credits. Stored on every edition.
LICENSES: dict[EditionKind, list[dict]] = {}
