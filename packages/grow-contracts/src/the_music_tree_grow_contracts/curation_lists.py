import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from itertools import pairwise
from typing import Literal, NotRequired, TypedDict

import pycountry

ADDITION_LABEL_COLUMN = "label"
GLOBAL_ROOTS_LIST = "global_roots"
EDGE_RELATIONS = ("classification", "derivation", "influence")
EDGE_ACTIONS = ("assert", "prohibit")
EDGE_COLUMNS = ("decision_id", "item_id", "relation", "target_item_id", "action", "reason")
"""Columns of an exported genre edge rule, and the header order of `genre_edges.csv`."""

ITEM_ID_PATTERN = r"Q[0-9]+|LOCAL:[a-z0-9-]+"
"""A Wikidata QID, or a pipeline-synthesized `LOCAL:<slug>` id for an item Wikidata lacks."""

ITEM_ID_COLUMNS = frozenset(
    {
        "item_id",
        "overview_item_id",
        "genre_item_id",
        "over_item_id",
        "context_item_id",
        "root_item_id",
        "pop_child_item_id",
        "replacement_item_id",
        "expression_item_id",  # Kept for the history of expression_styles.
        "style_item_id",
        "source_item_id",
        "target_item_id",
    }
)
GRAPH_ITEM_ID_PATTERN = r"Q[1-9][0-9]*|LOCAL:[a-z0-9]+(?:-[a-z0-9]+)*"
"""The regional graph contract's item id (genre-kit `genre_graph.schema.json`): stricter than `ITEM_ID_PATTERN`."""
GENERATED_ID_PREFIXES = ("LOCAL:region-", "LOCAL:identity-", "LOCAL:intersection-")
"""Id prefixes of the overviews the pipeline generates: no curator may create them."""
COMBINED_ID_PREFIX = "LOCAL:combined-"
"""Id prefix of the combined genres the pipeline generates (a genre at a place): no curator may create them. Not in
`GENERATED_ID_PREFIXES`, which means "overview"."""
ENTITY_ID_PATTERN = r"[a-z]{4}[0-9]{4}|Q[0-9]+(@-?[1-9][0-9]*)?"
"""A Glottocode, the QID of a Wikidata-only cultural entity, or one dated period of a split QID (`Q33946@1918`)."""

ENTITY_ID_COLUMNS = frozenset(
    {
        "entity_id",
        "child_entity_id",
        "parent_entity_id",
        "member_entity_id",
        "head_entity_id",
        "predecessor_entity_id",
        "successor_entity_id",
        "period_entity_id",
        "region_entity_id",
        "place_id",
        "child_id",
        "parent_id",
    }
)
TRADITION_ID_COLUMNS = frozenset({"wikidata_id", "from_wikidata_id", "to_wikidata_id"})
"""Columns holding the QID of a Wikidata music tradition."""
ISO_3166_QIDS_LIST = "iso_3166_qids"
REGION_PARENT_LIST = "region_parent_overrides"
QID_ENTITY_LISTS = frozenset({"entity_additions"})
"""Entity lists whose `entity_id` is always a QID: a Glottocode already comes from Glottolog."""
IDENTITY_PERIODS_LIST = "identity_periods"
IDENTITY_PLACES_LIST = "identity_places"
IDENTITY_LANGUAGES_LIST = "identity_languages"
SONG_ORIGINS_LIST = "song_origins"
COMBINED_GENRE_TARGETS_LIST = "combined_genre_targets"
LANGUAGE_CODE_PATTERN = r"[a-z]{3}"
IDENTITY_KINDS = ("linguistic", "ethnocultural", "religious")
_IDENTITY_TOKEN = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
IDENTITY_PERIOD_ID_PATTERN = rf"identity:{_IDENTITY_TOKEN}@{_IDENTITY_TOKEN}"
COLUMN_CHOICES: dict[str, dict[str, tuple[str, ...]]] = {
    IDENTITY_PERIODS_LIST: {"kind": IDENTITY_KINDS},
    "federated_state_overrides": {"action": ("add", "remove")},
    "entity_lineage_overrides": {"action": ("add", "remove")},
    "tradition_link_overrides": {"kind": ("lineage", "association"), "action": ("add", "remove")},
    "global_genre_scene": {"scene": ("commercial", "underground")},
    "synthetic_overview_resolutions": {"action": ("replace", "remove")},
    "regional_overview_types": {"overview_type": ("current", "historical")},
    "genre_merges": {"operation": ("replace", "merge")},
    "region_overrides": {"region_id": ("americas", "europe", "africa", "asia", "oceania", "religions")},
    "entity_additions": {"entity_kind": ("cultural_region", "macro_region", "city", "subdivision", "country")},
    "entity_period_splits": {"entity_kind": ("cultural_region", "macro_region", "city", "subdivision", "country")},
    ISO_3166_QIDS_LIST: {"decision": ("map", "unmapped")},
    REGION_PARENT_LIST: {"action": ("add", "remove")},
}
"""Per list, the closed set of values of its enumerated columns."""
INT_COLUMNS = frozenset({"start_year", "end_year"})
BOOL_COLUMNS = frozenset({"is_default", "is_overview", "is_open_ended", "is_open_start"})
OPTIONAL_COLUMNS = frozenset(
    {
        "genre_item_id",
        "replacement_item_id",
        "entity_id",
        "entity_kind",
        "youtube_video_id",
        "unplayable_reason",
        "summary",
        *INT_COLUMNS,
    }
)
GENRE_ALIAS_LIST = "genre_alias"
GENRE_ALIAS_COLUMNS = ("musicbrainz_genre_name", "wikidata_genre_name", "target_item_id", "reason")
LOCATION_ALIASES_LIST = "location_aliases"
LOCATION_ALIAS_COLUMNS = ("alias_qid", "canonical_qid", "reason")
QID_PATTERN = r"Q[1-9][0-9]*"
LOCATION_QID_COLUMNS = frozenset(LOCATION_ALIAS_COLUMNS[:2])
ISO_3166_CODE_PATTERN = r"[A-Z]{2}(?:-[A-Z0-9]{1,3})?"
GENRE_RETIREMENT_WAVE_APPROVALS_LIST = "genre_retirement_wave_approvals"
SHA256_PATTERN = r"[0-9a-f]{64}"
"""A lowercase hex SHA-256 digest: the fingerprint Gold logs for a genre retirement wave it held."""
"""An ISO 3166-1 alpha-2 country code or an ISO 3166-2 subdivision code. Shape only: the code's existence is checked by the pipelines against the iso-codes inventory."""
# `wikidata_id` is a tradition column elsewhere, so this list narrows it to a QID of its own: a stricter, optional one.
LIST_OPTIONAL_COLUMNS: dict[str, frozenset[str]] = {
    ISO_3166_QIDS_LIST: frozenset({"wikidata_id"}),
    IDENTITY_PERIODS_LIST: frozenset({"overview_item_id"}),
    SONG_ORIGINS_LIST: frozenset({"place_id"}),
    COMBINED_GENRE_TARGETS_LIST: frozenset({"target_item_id"}),
}
LIST_QID_COLUMNS: dict[str, frozenset[str]] = {ISO_3166_QIDS_LIST: frozenset({"wikidata_id"})}


def validate_location_aliases(pairs: Iterable[tuple[str, object]]) -> dict[str, str]:
    """Validate the entire list before indexing it by alias, so duplicates cannot disappear."""
    pairs = list(pairs)
    invalid_aliases = sorted({alias for alias, _ in pairs if not re.fullmatch(QID_PATTERN, alias)})
    if invalid_aliases:
        raise ValueError(f"Location aliases must be Wikidata QIDs: {invalid_aliases}")
    duplicates = sorted(alias for alias, count in Counter(alias for alias, _ in pairs).items() if count > 1)
    if duplicates:
        raise ValueError(f"Duplicate location aliases: {', '.join(duplicates)}")
    validated: list[tuple[str, str]] = []
    for alias, canonical in sorted(pairs, key=lambda pair: pair[0]):
        if not isinstance(canonical, str) or not re.fullmatch(QID_PATTERN, canonical):
            raise ValueError(f"Location alias {alias}: canonical_qid must be a Wikidata QID")
        if alias == canonical:
            raise ValueError(f"Location alias {alias} must differ from its canonical QID")
        validated.append((alias, canonical))
    chained = sorted({alias for alias, _ in validated} & {canonical for _, canonical in validated})
    if chained:
        raise ValueError(f"Location alias targets must not themselves be aliases: {', '.join(chained)}")
    return dict(validated)


def validate_identity_registry(periods: Iterable[Mapping[str, str | None]], places: Iterable[tuple[str, str]]) -> None:
    """Validate the whole identity registry: `periods` rows of `identity_periods`, `places` as (period_id, place_id)
    pairs of `identity_places`. A blank or null year leaves that bound open; `end_year` is exclusive."""
    public_ids: dict[str, str] = {}
    kinds: dict[str, str | None] = {}
    spans: dict[str, list[tuple[float, float, str]]] = {}
    adopted: dict[str, str] = {}
    for period in sorted(periods, key=lambda row: str(row["period_id"])):
        period_id = str(period["period_id"])
        if not re.fullmatch(IDENTITY_PERIOD_ID_PATTERN, period_id):
            raise ValueError(f"Identity period id {period_id} must be identity:<key>@<period>, lowercase slugs")
        identity, label = period_id.split("@")
        public_id = f"{identity.removeprefix('identity:')}-{label}"
        if public_id in public_ids:
            raise ValueError(f"Identity periods {public_ids[public_id]} and {period_id} give the same public id")
        public_ids[public_id] = period_id
        if kinds.setdefault(identity, period.get("kind")) != period.get("kind"):
            raise ValueError(f"{identity} has periods of different kinds")
        years = [int(year) if (year := period.get(column)) else None for column in ("start_year", "end_year")]
        if 0 in years:
            raise ValueError(f"Identity period {period_id}: there is no year 0")
        start = float("-inf") if years[0] is None else years[0]
        end = float("inf") if years[1] is None else years[1]
        if start >= end:
            raise ValueError(f"Identity period {period_id} is empty: end_year must be after start_year")
        spans.setdefault(identity, []).append((start, end, period_id))
        overview = period.get("overview_item_id")
        if not overview:
            continue
        if not re.fullmatch(GRAPH_ITEM_ID_PATTERN, overview):
            raise ValueError(f"Identity period {period_id}: invalid overview_item_id {overview}")
        if overview.startswith(GENERATED_ID_PREFIXES):
            raise ValueError(f"Identity period {period_id}: {overview} is a generated id, adopt a curated overview")
        if overview in adopted:
            raise ValueError(f"Identity periods {adopted[overview]} and {period_id} adopt the same overview {overview}")
        adopted[overview] = period_id
    for identity_spans in spans.values():
        identity_spans.sort()
        for (_, end, first), (start, _, second) in pairwise(identity_spans):
            if start < end:
                raise ValueError(f"Identity periods {first} and {second} overlap")
    unknown = sorted({period_id for period_id, _ in places} - set(public_ids.values()))
    if unknown:
        raise ValueError(f"Identity places name unknown periods: {', '.join(unknown)}")


@cache
def language_codes() -> frozenset[str]:
    """ISO 639-3 codes for individual languages and macrolanguages, not special values."""
    return frozenset(language.alpha_3 for language in pycountry.languages if language.scope != "S")


def validate_identity_languages(period_ids: Iterable[str], pairs: Iterable[tuple[str, str]]) -> None:
    """Validate the period references and ISO 639-3 codes of (period_id, language_code) pairs."""
    known_periods, known_codes = set(period_ids), language_codes()
    unknown_periods: set[str] = set()
    unknown_codes: set[str] = set()
    for period_id, code in pairs:
        if period_id not in known_periods:
            unknown_periods.add(period_id)
        if code not in known_codes:
            unknown_codes.add(code)
    if unknown_periods:
        raise ValueError(f"Identity languages name unknown periods: {', '.join(sorted(unknown_periods))}")
    if unknown_codes:
        raise ValueError(f"Identity languages name unknown ISO 639-3 codes: {', '.join(sorted(unknown_codes))}")


def is_optional_column(column: str, list_name: str) -> bool:
    return column in OPTIONAL_COLUMNS or column in LIST_OPTIONAL_COLUMNS.get(list_name, frozenset())


def qid_columns(list_name: str) -> frozenset[str]:
    return LOCATION_QID_COLUMNS | LIST_QID_COLUMNS.get(list_name, frozenset())


def validate_iso_3166_decision(decision: str, wikidata_id: str) -> None:
    """A `map` names the Wikidata item of its code; `unmapped` declares that no item stands for it."""
    if decision == "map" and not wikidata_id:
        raise ValueError("Required when decision is map")
    if decision == "unmapped" and wikidata_id:
        raise ValueError("Must be empty when decision is unmapped")


REASON_COLUMN = "reason"
DECISION_ID_COLUMN = "decision_id"
PROVENANCE_COLUMNS = (DECISION_ID_COLUMN, "decision_source", REASON_COLUMN)
"""Provenance of a regional graph decision: the contract's `{decisionId, source, rationale}`, `reason` being the
rationale."""
KEY_MAX_LENGTH = 512
"""`CurationEntry.key` column length: a longer (joined) key is a validation error, not a database one."""


Source = Literal["wikidata", "musicbrainz", "gold", "geohistory"]
"""The pipeline consuming the list."""


class CurationColumnSpec(TypedDict):
    name: str
    kind: str
    optional: bool
    choices: NotRequired[list[str]]


@dataclass(frozen=True)
class CurationList:
    source: Source
    key: tuple[str, ...]
    columns: tuple[str, ...]
    """Exact CSV header order."""
    description: str

    @property
    def value_columns(self) -> tuple[str, ...]:
        return tuple(c for c in self.columns if c not in self.key and c != REASON_COLUMN)

    @property
    def has_reason(self) -> bool:
        return REASON_COLUMN in self.columns

    def column_specs(self, list_name: str) -> tuple[CurationColumnSpec, ...]:
        qids = qid_columns(list_name)
        choices = COLUMN_CHOICES.get(list_name, {})

        def spec(c: str) -> CurationColumnSpec:
            result: CurationColumnSpec = {
                "name": c,
                "kind": "item_id"
                if c in ITEM_ID_COLUMNS
                else "qid"
                if c in qids
                else "tradition_id"
                if c in TRADITION_ID_COLUMNS
                else "entity_id"
                if c in ENTITY_ID_COLUMNS
                else "int"
                if c in INT_COLUMNS
                else "bool"
                if c in BOOL_COLUMNS
                else "text",
                "optional": is_optional_column(c, list_name) and c not in self.key,
            }
            if c in choices:
                result["choices"] = list(choices[c])
            return result

        return tuple(spec(c) for c in self.columns)


def _item_list(description: str, *extra: str, source: Source = "wikidata") -> CurationList:
    return CurationList(source, ("item_id",), ("item_id", "reason", *extra), description)


def _graph_list(key: tuple[str, ...], values: tuple[str, ...], description: str) -> CurationList:
    return CurationList("gold", key, (*key, *values, *PROVENANCE_COLUMNS), description)


CURATION_LISTS: dict[str, CurationList] = {
    "genre_additions": CurationList(
        "wikidata",
        ("item_id",),
        ("item_id", "is_overview", ADDITION_LABEL_COLUMN, *PROVENANCE_COLUMNS),
        "Genre nodes Wikidata lacks: global parents (`LOCAL:` id, `is_overview` false). Regional overview rows "
        "(`is_overview` true) are legacy, kept editable and removable; new overviews come from `place_anchorings`. "
        "Listed first so a CSV import declares an item before the graph lists use it.",
    ),
    "capitalized_words": CurationList(
        "wikidata",
        ("word",),
        ("word", "capitalized", "reason"),
        "Words kept capitalized when sentence-casing display labels.",
    ),
    "duplicate_genres": _item_list("Wikidata duplicates of another item sharing the same name, dropped."),
    "indigenous_to_exclusions": _item_list("Items whose `indigenous to` claim is ignored for regional classification."),
    "label_overrides": CurationList(
        "wikidata",
        ("item_id",),
        ("item_id", "display_label", "reason"),
        "Explicit display label for an item, overriding sentence-casing.",
    ),
    "forced_global_genres": _item_list(
        "Genres kept global although a parent is regional; their own regional sources are ignored."
    ),
    "out_of_scope_genres": _item_list("Items that aren't a music genre at all (Wikidata misclassification), pruned."),
    "overview_reclassifications": _item_list(
        "Genre items reclassified as regional overview items; the item must be an existing Wikidata item."
    ),
    "global_roots": _graph_list(
        ("item_id",),
        (),
        "Genres accepted as roots of the global tree; any other root is flagged for review. The graph's "
        "`globalRoots` must equal this list.",
    ),
    "regional_anchorings": _graph_list(
        ("item_id", "overview_item_id"),
        (),
        "Frozen: replaced by `place_anchorings` (#910), removed once production pipelines read it.",
    ),
    "place_anchorings": _graph_list(
        ("item_id", "place_id"),
        (),
        "Place a genre is anchored on: any region map node (`QID` or `QID@year`); Gold resolves the overviews "
        "with the-music-tree-geography's `resolve_place_anchors`.",
    ),
    "genre_merges": _graph_list(
        ("source_item_id", "target_item_id"),
        ("operation",),
        "A node merged into another through the graph: the source is retired, and with both operations its children, "
        "other relations and attributions move to the target and the two scenes are united (different scenes fail). "
        "`operation` chooses whose placement is kept (classification parents, display anchor and global root status; "
        "the other's classification parents are dropped) and which stable id survives: with `merge` the target's (the "
        "source's id redirects to it), with `replace` the source's (the target takes it and its previous id redirects "
        "to it; a source absent from the graph leaves the target's placement).",
    ),
    "regional_overview_types": _graph_list(
        ("item_id",),
        ("overview_type",),
        "Whether a regional overview (Wikidata item or generated `LOCAL:` one) is `current` or `historical`, "
        "overriding the type Gold derives; an overview with neither a derived type nor an entry fails the export.",
    ),
    "synthetic_overview_resolutions": CurationList(
        "gold",
        ("item_id",),
        ("item_id", "action", "replacement_item_id", "reason"),
        "Generated `LOCAL:region-*` overviews retired by hand: `replace` moves its children under "
        "`replacement_item_id`, `remove` drops the node. Without an entry, the pipeline keeps the overview.",
    ),
    "technique_genres": _item_list("Compositional or performance techniques, not genres, pruned."),
    "theme_genres": _item_list("Items organized around a subject, theme or subculture rather than a sound, pruned."),
    "umbrella_non_stylistic_genres": _item_list(
        "Appellations without a coherent style (e.g. French touch) or genres too broad to keep as global nodes, "
        "dropped."
    ),
    "umbrella_stylistic_genres": _item_list(
        "Global genres kept in the tree only to group sub-genres: no song is assigned to them directly.",
        source="gold",
    ),
    "global_genre_scene": CurationList(
        "gold",
        ("item_id",),
        ("item_id", "scene", "reason"),
        "Global genres the front displays as the commercial or the underground side of their parent.",
    ),
    "accepted_non_genre_tags": CurationList(
        "gold",
        ("musicbrainz_genre_name",),
        ("musicbrainz_genre_name", "reason"),
        "MusicBrainz genre tags that are permanent non-genre noise, accepted as unmatched.",
    ),
    "musicbrainz_free_genre_tags": CurationList(
        "musicbrainz",
        ("musicbrainz_tag_name",),
        ("musicbrainz_tag_name", "reason"),
        "Free MusicBrainz tags that are not official MusicBrainz genres but are kept as genre tags.",
    ),
    "global_genre_pop_side": CurationList(
        "gold",
        ("root_item_id", "pop_child_item_id"),
        ("root_item_id", "pop_child_item_id", "reason"),
        "Direct children of a global root exported on its pop side.",
    ),
    GENRE_ALIAS_LIST: CurationList(
        "gold",
        ("musicbrainz_genre_name",),
        GENRE_ALIAS_COLUMNS,
        "MusicBrainz tags matched to genres by stable identity.",
    ),
    "genre_disambiguation": CurationList(
        "gold",
        ("musicbrainz_genre_name", "item_id"),
        ("musicbrainz_genre_name", "item_id", "is_default", "reason"),
        "Candidate genres of an ambiguous MusicBrainz tag: a song gets the candidate in the lineage of one of its "
        "other genres, else the default.",
    ),
    "genre_disambiguation_context": CurationList(
        "gold",
        ("musicbrainz_genre_name", "item_id", "context_item_id"),
        ("musicbrainz_genre_name", "item_id", "context_item_id", "reason"),
        "On a song also carrying context_item_id (or a genre under it), an ambiguous tag resolves to item_id.",
    ),
    "song_genre": CurationList(
        "musicbrainz",
        ("musicbrainz_recording_id",),
        ("musicbrainz_recording_id", "genre_item_id", *PROVENANCE_COLUMNS),
        "Genre an admin assigned to a song, overriding its MusicBrainz tags.",
    ),
    SONG_ORIGINS_LIST: CurationList(
        "gold",
        ("musicbrainz_recording_id",),
        ("musicbrainz_recording_id", "place_id", *PROVENANCE_COLUMNS),
        "Place a song comes from, overriding the place found in its tags or its artist. An empty `place_id` means "
        "the song has no origin.",
    ),
    COMBINED_GENRE_TARGETS_LIST: CurationList(
        "gold",
        ("item_id", "place_id"),
        ("item_id", "place_id", "target_item_id", "reason"),
        "Genre the songs of `item_id` from `place_id` get, replacing the automatic choice. An empty `target_item_id` "
        "forces a generated combined genre.",
    ),
    "recording_youtube_video": CurationList(
        "musicbrainz",
        ("musicbrainz_recording_id",),
        ("musicbrainz_recording_id", "youtube_video_id", "unplayable_reason", "reason"),
        "YouTube video an admin set on a song, with the unplayable reason when it can't be played.",
    ),
    "essential_songs": CurationList(
        "gold",
        ("item_id", "musicbrainz_recording_id"),
        ("item_id", "musicbrainz_recording_id", "position", "reason"),
        "Songs an admin picked as essential for a genre, in order. Grow applies edits to the genre at once; Gold only checks each MBID exists.",
    ),
    "summary_overrides": CurationList(
        "gold",
        ("item_id",),
        ("item_id", "summary", "reason"),
        "Genre summary an admin wrote, overriding the Wikipedia one.",
    ),
    "genre_precedence": CurationList(
        "gold",
        ("item_id", "over_item_id"),
        ("item_id", "over_item_id", "reason"),
        "On a song carrying both genres, the first, more precise one wins over the second.",
    ),
    "entity_additions": CurationList(
        "geohistory",
        ("entity_id",),
        ("entity_id", "entity_kind", "reason"),
        "Wikidata items ingested as cultural entities although no bulk class covers them; a blank `entity_kind` "
        "keeps them undrawn, `cultural_region` or `macro_region` makes them a map zone, `city` a point under its administrative unit, `subdivision` a drawn administrative unit (a former region), "
        "`country` a former state (civilization, colony) drawn from a historical source; dated by its time span. "
        "`cultural_region` replaces a Wikidata type, as `subdivision` and `country` do.",
    ),
    ISO_3166_QIDS_LIST: CurationList(
        "geohistory",
        ("code",),
        ("code", "decision", "wikidata_id", "reason"),
        "Wikidata item of each ISO 3166-1 alpha-2 country code and ISO 3166-2 subdivision code: `map` names it, "
        "`unmapped` declares that no item stands for the code. Several codes may share one item. Wikidata is not "
        "followed for these codes: a drift from it is reported, not applied.",
    ),
    GENRE_RETIREMENT_WAVE_APPROVALS_LIST: CurationList(
        "gold",
        ("fingerprint",),
        ("fingerprint", "reason"),
        "Approves one genre retirement wave that Gold held above its guard: `fingerprint` is the one Gold logged "
        "for that wave, and a wave whose fingerprint is absent here stays held.",
    ),
    LOCATION_ALIASES_LIST: CurationList(
        "geohistory",
        ("alias_qid",),
        LOCATION_ALIAS_COLUMNS,
        "Wikidata QIDs for the same place, each pointing directly to one canonical place QID. "
        "Does not select dates, a label, coordinates or geometry.",
    ),
    "entity_exclusions": CurationList(
        "geohistory",
        ("entity_id",),
        ("entity_id", "reason"),
        "Cultural entities dropped, with their membership and succession edges.",
    ),
    REGION_PARENT_LIST: CurationList(
        "geohistory",
        ("child_id", "parent_id"),
        ("child_id", "parent_id", "action", "reason"),
        "Undated parent of a region on the region map: `add` attaches the child to one more parent, `remove` drops a "
        "sourced link. A link holds while both regions exist. A transfer between coexisting parents is a split of the "
        "child (`entity_period_splits`), one row per period.",
    ),
    "entity_lineage_overrides": CurationList(
        "geohistory",
        ("member_entity_id", "head_entity_id"),
        ("member_entity_id", "head_entity_id", "action", "reason"),
        "Lineage of a present-day country on the region map: `add` makes an entity a member of the head's lineage, "
        "`remove` drops one succession reached.",
    ),
    "entity_succession_removals": CurationList(
        "geohistory",
        ("predecessor_entity_id", "successor_entity_id"),
        ("predecessor_entity_id", "successor_entity_id", "reason"),
        "Successions (Wikidata P1365/P1366) dropped before Silver: a curated living cultural region does not inherit "
        "the succession of the state that shared its QID.",
    ),
    "historical_periods": CurationList(
        "geohistory",
        ("period_entity_id",),
        ("period_entity_id", "region_entity_id", "reason"),
        "A former state that is a historical period of a living cultural region: the period borrows the region's "
        "footprint when it has none, and the region map lists it under the zone. The region keeps no dates.",
    ),
    "entity_period_splits": CurationList(
        "geohistory",
        ("wikidata_id", "start_year"),
        ("wikidata_id", "start_year", "end_year", "entity_kind", "reason"),
        "A Wikidata item that stands for several dated cultural entities: each period is the entity `<QID>@<start_year>` "
        "(BCE negative, no year 0), running from its start year to its end year. The next period starts at that end "
        "year (a shared year is a handover, not an overlap); a blank `end_year` leaves the last period open. A blank "
        "`entity_kind` keeps the QID's own kind. The periods replace the QID's own dates.",
    ),
    "federated_state_overrides": CurationList(
        "geohistory",
        ("entity_id",),
        ("entity_id", "action", "reason"),
        "Administrative units the region map always draws as federated states, even without a genre: `add` flags one "
        "Wikidata does not class as a federated state, `remove` unflags one it does.",
    ),
    "entity_time_span_overrides": CurationList(
        "geohistory",
        ("entity_id",),
        ("entity_id", "start_year", "end_year", "is_open_ended", "is_open_start", "reason"),
        "Start and end year of a cultural entity (BCE negative, no year 0), overriding the sourced dates; a blank "
        "year keeps the sourced one. `is_open_ended` true removes the sourced end (no end, not a former state); it "
        "excludes an `end_year`. `is_open_start` true removes the sourced start (no start); it excludes a `start_year`.",
    ),
    "region_overrides": CurationList(
        "geohistory",
        ("entity_id",),
        ("entity_id", "region_id", "reason"),
        "Region of a genealogy column's entity, overriding its area-weighted continent: for transcontinental states "
        "and religions.",
    ),
    "tradition_additions": CurationList(
        "geohistory",
        ("wikidata_id",),
        ("wikidata_id", "reason"),
        "Wikidata items ingested as music traditions although no detection rule covers them.",
    ),
    "tradition_exclusions": CurationList(
        "geohistory",
        ("wikidata_id",),
        ("wikidata_id", "reason"),
        "Music traditions dropped, with their placements and links.",
    ),
    "cultural_place_overrides": CurationList(
        "geohistory",
        ("child_entity_id",),
        ("child_entity_id", "parent_entity_id", "reason"),
        "Geographic anchor for music associated with a language or ethnic group. An explicit tradition "
        "placement takes priority.",
    ),
    "tradition_placement_overrides": CurationList(
        "geohistory",
        ("wikidata_id",),
        ("wikidata_id", "entity_id", "start_year", "end_year", "reason"),
        "Cultural entity and start and end year (BCE negative, no year 0) placing a music tradition, overriding the "
        "derived ones; a blank field keeps the derived value. One row per tradition: further places go in "
        "`tradition_extra_places`.",
    ),
    "tradition_extra_places": CurationList(
        "geohistory",
        ("wikidata_id", "entity_id"),
        ("wikidata_id", "entity_id", "reason"),
        "Further places a music tradition is listed on beside its anchor (a successor state's heirs).",
    ),
    "genre_origins": CurationList(
        "geohistory",
        ("item_id", "place_id"),
        ("item_id", "place_id", "reason"),
        "Places where a genre was born, replacing its country of origin claims. One row per place. An origin neither "
        "anchors the genre nor makes it regional, and stays on a state that no longer exists.",
    ),
    IDENTITY_PERIODS_LIST: CurationList(
        "geohistory",
        ("period_id",),
        (
            "period_id",
            "label",
            "adjective",
            "kind",
            "definition",
            "start_year",
            "end_year",
            "overview_item_id",
            "source",
            "reason",
        ),
        "Periods of a cultural identity, `identity:<key>@<period>`, with its `adjective` (music of Francophone "
        "Belgium). Periods of one identity never overlap; `end_year` is exclusive and a blank year leaves the bound "
        "open (BCE negative, no year 0). `overview_item_id` adopts a curated overview instead of generating one.",
    ),
    IDENTITY_PLACES_LIST: CurationList(
        "geohistory",
        ("period_id", "place_id"),
        ("period_id", "place_id", "reason"),
        "Places a cultural identity period is established in, one row per place.",
    ),
    IDENTITY_LANGUAGES_LIST: CurationList(
        "geohistory",
        ("period_id", "language_code"),
        ("period_id", "language_code", "reason"),
        "Reviewed ISO 639-3 languages associated with a cultural identity period. No inheritance or place inference.",
    ),
    "tradition_link_overrides": CurationList(
        "geohistory",
        ("from_wikidata_id", "to_wikidata_id", "kind"),
        ("from_wikidata_id", "to_wikidata_id", "kind", "action", "reason"),
        "Links between music traditions, `lineage` or `association`: `add` adds one, `remove` drops a derived one.",
    ),
}

GRAPH_LISTS = frozenset(
    {
        "genre_additions",
        "global_roots",
        "regional_anchorings",
        "place_anchorings",
        "genre_merges",
        "regional_overview_types",
    }
)
"""Lists carrying regional graph decisions: each has provenance, strict item ids and graph-wide checks
(grow's `curation/rule_set.py`). `genre_additions` precedes the other graph lists in `CURATION_LISTS` so a CSV import declares an item
before any row uses it."""

GRAPH_PAIR_LISTS = frozenset({"regional_anchorings", "genre_merges"})
"""Graph lists keyed by two item ids, which must differ."""

ADDITION_LISTS = frozenset({"genre_additions"})
"""Lists whose rows create a node: their `label` is the item's only name until it reaches the tree."""

ITEM_PAIR_LISTS = frozenset({"genre_precedence"})
"""Lists keyed by two distinct item ids, the first winning over the second, so the pipeline fails on a cycle of such
rules."""

EXCLUDED_GENRE_LISTS = {
    "theme": "theme_genres",
    "technique": "technique_genres",
    "out_of_scope": "out_of_scope_genres",
    "duplicate": "duplicate_genres",
}
"""Admin genre-exclusion category -> the pruning list recording it."""

EXCLUSIVE_LISTS = frozenset(EXCLUDED_GENRE_LISTS.values())
"""An item_id may sit in at most one of these lists: each prunes it for a different reason."""

PRUNING_LISTS = EXCLUSIVE_LISTS | {"umbrella_non_stylistic_genres"}
"""An item_id in any of these lists is dropped from the tree by the pipeline, so no other rule may rely on it."""
