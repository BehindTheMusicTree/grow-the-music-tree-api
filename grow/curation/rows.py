import csv
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from django.db import connections, models
from django.utils import timezone
from the_music_tree_genre_kit.criteria.CriteriaTreeName import CriteriaTreeName
from the_music_tree_grow_contracts.curation_lists import (
    ADDITION_LISTS,
    BOOL_COLUMNS,
    COLUMN_CHOICES,
    COMBINED_GENRE_TARGETS_LIST,
    COMBINED_ID_PREFIX,
    CURATION_LISTS,
    EDGE_COLUMNS,
    ENTITY_ID_COLUMNS,
    ENTITY_ID_PATTERN,
    EXCLUSIVE_LISTS,
    GENERATED_ID_PREFIXES,
    GENRE_ALIAS_LIST,
    GENRE_RETIREMENT_WAVE_APPROVALS_LIST,
    GRAPH_ITEM_ID_PATTERN,
    GRAPH_LISTS,
    GRAPH_PAIR_LISTS,
    IDENTITY_LANGUAGES_LIST,
    IDENTITY_PERIODS_LIST,
    INT_COLUMNS,
    ISO_3166_CODE_PATTERN,
    ISO_3166_QIDS_LIST,
    ITEM_ID_COLUMNS,
    ITEM_ID_PATTERN,
    ITEM_PAIR_LISTS,
    KEY_MAX_LENGTH,
    LANGUAGE_CODE_PATTERN,
    LOCATION_ALIASES_LIST,
    PRUNING_LISTS,
    QID_ENTITY_LISTS,
    QID_PATTERN,
    REGION_PARENT_LIST,
    SHA256_PATTERN,
    SONG_ORIGINS_LIST,
    TRADITION_ID_COLUMNS,
    is_optional_column,
    language_codes,
    qid_columns,
    validate_iso_3166_decision,
    validate_location_aliases,
)

from grow.curation.local_genres import GENERATED_OVERVIEW_PREFIX
from grow.genre_music.source_gate import lock_catalogue_sources

KEY_SEPARATOR = "\t"
POP_SIDE_LIST = "global_genre_pop_side"
UMBRELLA_LIST = "umbrella_stylistic_genres"
SCENE_LIST = "global_genre_scene"
EDGES_FILE = "genre_edges"
SEED_DIR = Path(__file__).parent / "seed"
WRITE_LOCK_ID = 0x63757261  # pg advisory lock key, "cura"

UpsertResult = Literal["created", "updated", "unchanged"]


class InvalidRow(ValueError):
    def __init__(self, errors: dict[str, str]):
        super().__init__(errors)
        self.errors = errors


class RowConflict(ValueError):
    """A valid row clashing with other entries: same key, exclusive lists, a precedence cycle or a second pop child."""


@dataclass(frozen=True)
class ParsedRow:
    key: str
    values: dict[str, Any]
    reason: str


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"", "false"}:
        return False
    if isinstance(value, str) and value.strip().lower() == "true":
        return True
    raise ValueError


def _check_synthetic_overview_resolution(parsed: dict[str, Any], errors: dict[str, str]) -> None:
    if not parsed["item_id"].startswith(GENERATED_OVERVIEW_PREFIX):
        errors["item_id"] = "Must be a generated LOCAL:region-<slug> overview"
    if parsed["action"] == "replace":
        errors["action"] = "Frozen: merge the overview with the merge-overview action of its genre"
    elif parsed["action"] == "remove" and parsed["replacement_item_id"]:
        errors["replacement_item_id"] = "Must be empty to remove an overview"


def _is_overview_row(row: dict[str, Any]) -> bool:
    try:
        return bool(_parse_bool(row.get("is_overview")))
    except ValueError:
        return False


def parse_row(list_name: str, row: dict[str, Any]) -> ParsedRow:
    """Validates a row keyed by the list's CSV column names into the entry's stored fields."""
    curation_list = CURATION_LISTS[list_name]
    errors: dict[str, str] = {}
    unknown = set(row) - set(curation_list.columns)
    for column in sorted(unknown):
        errors[column] = "Unknown column"
    parsed: dict[str, Any] = {}
    for column in curation_list.columns:
        value = row.get(column)
        if column in BOOL_COLUMNS:
            try:
                parsed[column] = _parse_bool(value)
            except ValueError:
                errors[column] = "Must be a boolean"
            continue
        if is_optional_column(column, list_name) and column not in curation_list.key and (value is None or value == ""):
            parsed[column] = ""
            continue
        if not isinstance(value, str) or not value.strip():
            errors[column] = "Required"
            continue
        if column in curation_list.key and KEY_SEPARATOR in value:
            errors[column] = "Must not contain a tab"
            continue
        if (column in ITEM_ID_COLUMNS and list_name in GRAPH_LISTS) or (
            list_name == GENRE_ALIAS_LIST and column == "target_item_id"
        ):
            if not re.fullmatch(GRAPH_ITEM_ID_PATTERN, value):
                errors[column] = "Must be a Wikidata QID (Q123) or a LOCAL:<lowercase-slug> id"
                continue
            if list_name == "genre_additions" and not value.startswith("LOCAL:") and not _is_overview_row(row):
                errors[column] = "Must be a LOCAL:<slug> id: only an overview may be a Wikidata item"
                continue
        elif column in ITEM_ID_COLUMNS and not re.fullmatch(ITEM_ID_PATTERN, value):
            errors[column] = "Must be a Wikidata QID (Q123) or a LOCAL:<slug> id"
            continue
        if list_name == ISO_3166_QIDS_LIST and column == "code" and not re.fullmatch(ISO_3166_CODE_PATTERN, value):
            errors[column] = "Must be an ISO 3166-1 alpha-2 or ISO 3166-2 code (FR, IT-TO)"
            continue
        if list_name == IDENTITY_LANGUAGES_LIST and column == "language_code":
            if not re.fullmatch(LANGUAGE_CODE_PATTERN, value):
                errors[column] = "Must be a lowercase ISO 639-3 code (wol)"
                continue
            if value not in language_codes():
                errors[column] = f"Unknown ISO 639-3 code {value}"
                continue
        if list_name == GENRE_RETIREMENT_WAVE_APPROVALS_LIST and column == "fingerprint":
            if not re.fullmatch(SHA256_PATTERN, value):
                errors[column] = "Must be a lowercase SHA-256 hex digest (64 characters)"
                continue
        if (column in qid_columns(list_name) and not re.fullmatch(QID_PATTERN, value)) or (
            column in TRADITION_ID_COLUMNS and not re.fullmatch(r"Q[0-9]+", value)
        ):
            errors[column] = "Must be a Wikidata QID (Q123)"
            continue
        choices = COLUMN_CHOICES.get(list_name, {}).get(column)
        if choices and value not in choices:
            errors[column] = "Must be one of " + ", ".join(choices)
            continue
        if column in ENTITY_ID_COLUMNS and list_name in QID_ENTITY_LISTS and not re.fullmatch(r"Q[0-9]+", value):
            errors[column] = "Must be a Wikidata QID (Q123)"
            continue
        if column in ENTITY_ID_COLUMNS and not re.fullmatch(ENTITY_ID_PATTERN, value):
            errors[column] = "Must be a Glottocode (abcd1234), a Wikidata QID (Q123) or a dated period (Q123@1918)"
            continue
        if column in INT_COLUMNS and not re.fullmatch(r"-?[1-9][0-9]*|0", value.strip()):
            errors[column] = "Must be an integer year"
            continue
        # Stored trimmed: a padded year would give a second key for the same period.
        parsed[column] = value.strip() if column in INT_COLUMNS else value
    if (
        not errors
        and list_name in ITEM_PAIR_LISTS | GRAPH_PAIR_LISTS | {"entity_succession_removals"}
        and len({parsed[c] for c in curation_list.key}) == 1
    ):
        errors[curation_list.key[-1]] = "Must differ from " + curation_list.key[0]
    if not errors and list_name == COMBINED_GENRE_TARGETS_LIST and parsed["target_item_id"] == parsed["item_id"]:
        errors["target_item_id"] = "Must differ from item_id"
    if not errors and list_name == LOCATION_ALIASES_LIST and parsed["alias_qid"] == parsed["canonical_qid"]:
        errors["canonical_qid"] = "Must differ from alias_qid"
    if not errors and list_name == ISO_3166_QIDS_LIST:
        try:
            validate_iso_3166_decision(parsed["decision"], parsed["wikidata_id"])
        except ValueError as e:
            errors["wikidata_id"] = str(e)
    if (
        not errors
        and list_name == "cultural_place_overrides"
        and parsed["child_entity_id"] == parsed["parent_entity_id"]
    ):
        errors["parent_entity_id"] = "Must differ from child_entity_id"
    if not errors and list_name == REGION_PARENT_LIST and parsed["child_id"] == parsed["parent_id"]:
        errors["parent_id"] = "Must differ from child_id"
    if not errors and list_name == "historical_periods" and parsed["period_entity_id"] == parsed["region_entity_id"]:
        errors["region_entity_id"] = "Must differ from period_entity_id"
    if not errors and list_name == "synthetic_overview_resolutions":
        _check_synthetic_overview_resolution(parsed, errors)
    if not errors and list_name == "entity_time_span_overrides" and parsed["is_open_ended"] and parsed["end_year"]:
        errors["end_year"] = "Must be empty when is_open_ended is true"
    if not errors and list_name == "entity_time_span_overrides" and parsed["is_open_start"] and parsed["start_year"]:
        errors["start_year"] = "Must be empty when is_open_start is true"
    if not errors and list_name == "entity_period_splits":
        # Year 0 has no id: a period `Q123@0` is rejected by ENTITY_ID_PATTERN.
        for column in ("start_year", "end_year"):
            if parsed[column] == "0":
                errors[column] = "Must not be year 0"
        if not errors and parsed["end_year"] and int(parsed["end_year"]) <= int(parsed["start_year"]):
            errors["end_year"] = "Must be after start_year"
    if errors:
        raise InvalidRow(errors)
    key = KEY_SEPARATOR.join(parsed[c] for c in curation_list.key)
    if len(key) > KEY_MAX_LENGTH:
        raise InvalidRow({curation_list.key[-1]: f"Key must be at most {KEY_MAX_LENGTH} characters"})
    return ParsedRow(
        key=key,
        values={c: parsed[c] for c in curation_list.value_columns},
        reason=parsed.get("reason", ""),
    )


def to_row(list_name: str, key: str, values: dict[str, Any], reason: str) -> dict[str, Any]:
    """The entry back as a row in CSV column order, booleans kept as booleans."""
    curation_list = CURATION_LISTS[list_name]
    fields = {**dict(zip(curation_list.key, key.split(KEY_SEPARATOR), strict=True)), **values, "reason": reason}
    # An optional or boolean column added to a list after its entries were stored has no stored value.
    return {
        c: fields.get(c, "")
        if is_optional_column(c, list_name)
        else fields.get(c, False)
        if c in BOOL_COLUMNS
        else fields[c]
        for c in curation_list.columns
    }


def to_csv_row(list_name: str, key: str, values: dict[str, Any], reason: str) -> dict[str, str]:
    return {
        c: ("true" if v else "") if c in BOOL_COLUMNS else v for c, v in to_row(list_name, key, values, reason).items()
    }


def lock_writes(queryset: models.QuerySet, *, projects_names: bool = False) -> None:
    """Serializes curation writes until the current transaction ends, so concurrent writes can't each pass the
    cross-row exclusivity and cycle checks against a state missing the other's row."""
    # Updating Criteria._name takes the source gate via a statement trigger. Match the graph publisher's order.
    if projects_names:
        lock_catalogue_sources(using=queryset.db)
    # ponytail: one lock for every list, per-list keys if curation writes ever contend.
    connection = connections[queryset.db]
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [WRITE_LOCK_ID])


LOCK_WAIT_MS = 3000


def bound_lock_wait(queryset: models.QuerySet) -> None:
    """Curation web writes wait at most LOCK_WAIT_MS for the write lock, then fail with CurationBusy (503)."""
    with connections[queryset.db].cursor() as cursor:
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", [f"{LOCK_WAIT_MS}ms"])


def find_exclusivity_conflict(
    queryset: models.QuerySet, list_name: str, key: str, exclude_pk: Any = None
) -> str | None:
    """The other exclusive list already holding this item_id, if any."""
    if list_name not in EXCLUSIVE_LISTS:
        return None
    others = queryset.filter(list_name__in=EXCLUSIVE_LISTS - {list_name}, key=key).exclude(pk=exclude_pk)
    return others.values_list("list_name", flat=True).first()


def find_precedence_cycle(
    queryset: models.QuerySet, list_name: str, key: str, exclude_pk: Any = None
) -> list[str] | None:
    """The genres, from winner back to winner, of the cycle the `key` rule would close with the list's others."""
    if list_name not in ITEM_PAIR_LISTS:
        return None
    winner, loser = key.split(KEY_SEPARATOR)
    beats: dict[str, list[str]] = {}
    for other in queryset.filter(list_name=list_name).exclude(pk=exclude_pk).values_list("key", flat=True):
        a, b = other.split(KEY_SEPARATOR)
        beats.setdefault(a, []).append(b)
    paths = {loser: [winner, loser]}
    stack = [loser]
    while stack:
        genre = stack.pop()
        if genre == winner:
            return paths[genre]
        for beaten in beats.get(genre, []):
            if beaten not in paths:
                paths[beaten] = [*paths[genre], beaten]
                stack.append(beaten)
    return None


def find_other_pop_child_error(
    queryset: models.QuerySet, list_name: str, key: str, exclude_pk: Any = None
) -> str | None:
    """Why `key` would give its root a second pop child, if it would: a root has at most one."""
    if list_name != POP_SIDE_LIST:
        return None
    root = key.split(KEY_SEPARATOR, 1)[0]
    others = queryset.filter(list_name=list_name, key__startswith=root + KEY_SEPARATOR).exclude(key=key)
    other_key = others.exclude(pk=exclude_pk).values_list("key", flat=True).first()
    if other_key is None:
        return None
    return f"{root} already has the pop child {other_key.split(KEY_SEPARATOR, 1)[1]}; a root has at most one"


def find_scene_split_error(
    queryset: models.QuerySet, list_name: str, parsed: ParsedRow, exclude_pk: Any = None
) -> str | None:
    """Why a scene row `parsed` would break a scene split, if it would. A classification rule is checked by
    `grow.curation.edges.find_edge_scene_split_error`."""
    if list_name != SCENE_LIST:
        return None
    from grow.curation.edges import classification_asserts
    from grow.curation.rule_set import (
        effective_items,
        global_parent_pairs,
        resolved_merges,
        scene_map,
        scene_violations,
    )

    scenes = scene_map(queryset.exclude(pk=exclude_pk))
    scenes[parsed.key] = parsed.values["scene"]
    resolution = resolved_merges(queryset)
    pairs = global_parent_pairs(queryset, classification_asserts(), resolution)
    violations = scene_violations(scenes, pairs, resolution)
    identities = effective_items(resolution, {parsed.key})
    # A split stored broken above the edited row is not this write's to repair: only a split the row is a child of counts.
    involved = [v for v in violations if v.items & (identities - {v.parent})]
    return involved[0].message if involved else None


def find_umbrella_leaf_error(list_name: str, key: str) -> str | None:
    """Why `key` can't be an umbrella, if it can't: a global genre without children leaves its songs no sub-genre.

    A genre not imported yet passes; the pipeline's own checks reject it."""
    if list_name != UMBRELLA_LIST:
        return None
    from the_music_tree_genre_kit.genre_graph.models import GenreGraphAccess, GraphScope

    from grow.genre_graph.service import DATASET_KEY
    from grow.model.criteria.children.genre.Genre import Genre
    from grow.model.criteria.Criteria import Criteria

    genre = Genre.objects.filter(tree_name=CriteriaTreeName.GLOBAL, wikidata_id=key).first()
    if genre is None:
        return None
    children = Criteria.objects.filter(parent=genre)
    if genre.graph_node_id is None:
        has_children = children.exists()
    else:
        # An admin-created sub-genre has no graph node, so only its legacy link says it exists.
        has_children = (
            children.filter(graph_node__isnull=True).exists()
            or GenreGraphAccess.objects.filter(
                dataset_id=DATASET_KEY, ancestor_id=genre.graph_node_id, scope=GraphScope.EXTENDED
            )
            .exclude(descendant_id=genre.graph_node_id)
            .exists()
        )
    return None if has_children else f"{genre.name} has no sub-genre, so it can't be an umbrella"


def precedence_cycle_error(cycle: list[str]) -> str:
    return "Would form the precedence cycle " + " over ".join(cycle)


def find_item_rules(queryset: models.QuerySet, item_id: str) -> models.QuerySet:
    """Entries referencing `item_id`: as their key, as part of a composite key, or as an item-id value."""
    query = models.Q(key=item_id) | models.Q(key__startswith=item_id + KEY_SEPARATOR)
    query |= models.Q(key__endswith=KEY_SEPARATOR + item_id)
    query |= models.Q(key__contains=KEY_SEPARATOR + item_id + KEY_SEPARATOR)
    for column in ITEM_ID_COLUMNS:
        query |= models.Q(**{f"values__{column}": item_id})
    return queryset.filter(query)


def find_excluded_edge_error(entries: models.QuerySet, list_name: str, key: str) -> str | None:
    """Why `key` can't join a pruning list, if it can't: a curated edge still names it."""
    if list_name not in PRUNING_LISTS:
        return None
    from grow.curation.edges import edge_rules
    from grow.curation.rule_set import find_excluded_edge_conflicts

    violations = find_excluded_edge_conflicts({key: list_name}, edge_rules())
    return violations[0].message if violations else None


def find_root_edge_error(entries: models.QuerySet, list_name: str, key: str) -> str | None:
    """Why `key` can't become an accepted global root, if it can't: a curated edge still classifies it under a genre."""
    if list_name != "global_roots":
        return None
    from grow.curation.edges import edge_rules
    from grow.curation.rule_set import find_root_parent_conflicts

    violations = find_root_parent_conflicts({key}, entries, edge_rules())
    return violations[0].message if violations else None


def _find_excluded_reference_error(
    entries: models.QuerySet, list_name: str, parsed: ParsedRow, exclude_pk: Any = None
) -> str | None:
    from grow.curation.rule_set import find_excluded_reference_error

    return find_excluded_reference_error(entries, list_name, parsed, exclude_pk)


def find_graph_error(entries: models.QuerySet, list_name: str, parsed: ParsedRow, exclude_pk: Any = None) -> str | None:
    """Why `parsed` would break a regional graph invariant, if it would: only the violations touching its own items,
    and those of the entry at `exclude_pk` it replaces (a renamed addition may still be referenced)."""
    renamed = entries.filter(pk=exclude_pk).exclude(key=parsed.key).first() if exclude_pk is not None else None
    if renamed is not None:
        local_error = _local_genre_error(renamed, replacement_key=parsed.key)
        if local_error:
            return local_error
    if exclude_pk is not None and renamed is None and list_name in ADDITION_LISTS and parsed.values.get("is_overview"):
        # Same key turned into an overview: a held `LOCAL:` genre loses its declaration like on a delete.
        previous = entries.filter(pk=exclude_pk).first()
        if previous is not None and not previous.values.get("is_overview"):
            local_error = _local_genre_error(previous)
            if local_error:
                return local_error
    if list_name in ADDITION_LISTS:
        replaced_addition = entries.filter(pk=exclude_pk).first() if exclude_pk is not None else None
        if replaced_addition is not None:
            adoption_error = _adopted_overview_error(entries, replaced_addition, parsed)
            if adoption_error:
                return adoption_error
        identity_error = _identity_edge_error(entries, parsed, renamed)
        if identity_error:
            return identity_error
    if list_name not in GRAPH_LISTS:
        return None
    from grow.curation.rule_set import declared_additions, find_graph_violations, graph_row_items, involving

    graph_entries = entries.filter(list_name__in=GRAPH_LISTS)
    others = graph_entries.exclude(pk=exclude_pk).exclude(list_name=list_name, key=parsed.key)
    rows = [(e.list_name, e.key, e.values) for e in others]
    rows.append((list_name, parsed.key, parsed.values))
    items = set(graph_row_items(list_name, parsed.key, parsed.values).values())
    replaced = graph_entries.filter(pk=exclude_pk).first() if exclude_pk is not None else None
    if replaced is not None:
        items |= set(graph_row_items(replaced.list_name, replaced.key, replaced.values).values())
    violations = involving(find_graph_violations(rows, declared_additions(entries)), items)
    return violations[0].message if violations else None


def find_graph_removal_error(entries: models.QuerySet, entry: Any) -> str | None:
    """Why deleting `entry` would break a regional graph invariant, if it would (e.g. a still-referenced addition)."""
    local_error = _local_genre_error(entry)
    if local_error:
        return local_error
    if entry.list_name in ADDITION_LISTS:
        adoption_error = _adopted_overview_error(entries, entry)
        if adoption_error:
            return adoption_error
        edge_error = _declaration_removal_error(entries, entry)
        if edge_error:
            return edge_error
    if entry.list_name not in GRAPH_LISTS:
        return None
    from grow.curation.rule_set import declared_additions, find_graph_violations, graph_row_items, involving

    others = entries.filter(list_name__in=GRAPH_LISTS).exclude(pk=entry.pk)
    violations = involving(
        find_graph_violations([(e.list_name, e.key, e.values) for e in others], declared_additions(entries)),
        graph_row_items(entry.list_name, entry.key, entry.values).values(),
    )
    return violations[0].message if violations else None


def _local_genre_error(entry: Any, replacement_key: str | None = None) -> str | None:
    """Why dropping `entry` (an addition or an accepted root, renamed to `replacement_key` if given) would leave a
    `LOCAL:` genre undeclared or unplaced, if it would."""
    from grow.curation.edges import edge_rules
    from grow.curation.local_genres import (
        ADDITIONS,
        ROOTS,
        find_local_genre_removal_error,
        stored_entry_keys,
    )

    if entry.list_name not in (ADDITIONS, ROOTS) or (entry.list_name == ADDITIONS and entry.values.get("is_overview")):
        return None
    keys = stored_entry_keys(exclude_pk=entry.pk)
    if replacement_key is not None:
        keys[entry.list_name].add(replacement_key)
    return find_local_genre_removal_error(keys, edge_rules(), {entry.key})


def _declaration_removal_error(entries: models.QuerySet, entry: Any) -> str | None:
    """Why dropping the addition `entry` would leave its `LOCAL:` item undeclared in a merge or an
    edge, if it would."""
    from grow.curation.edges import edge_rules
    from grow.curation.rule_set import (
        declared_additions,
        declared_edge_items,
        find_graph_violations,
        find_undeclared_local_edges,
        involving,
    )

    others = entries.exclude(pk=entry.pk)
    rows = [(e.list_name, e.key, e.values) for e in others.filter(list_name__in=GRAPH_LISTS)]
    violations = find_graph_violations(rows, declared_additions(others))
    violations += find_undeclared_local_edges(declared_edge_items(others), edge_rules())
    violations = involving(violations, {entry.key})
    return violations[0].message if violations else None


def _adopted_overview_error(entries: models.QuerySet, entry: Any, written: ParsedRow | None = None) -> str | None:
    """Why dropping the addition `entry`, or replacing it with `written`, would leave an identity period adopting
    something that is no longer an overview, if it would. The stored graph can't vouch for it: an imported addition's
    node only exists because of this row."""
    if not entry.values.get("is_overview"):
        return None
    if written is not None and written.key == entry.key and written.values.get("is_overview"):
        return None
    periods = entries.filter(list_name=IDENTITY_PERIODS_LIST, values__overview_item_id=entry.key)
    period = periods.order_by("key").values_list("key", flat=True).first()
    return f"{period} adopts the overview {entry.key}" if period else None


def _identity_edge_error(entries: models.QuerySet, parsed: ParsedRow, renamed: Any) -> str | None:
    """Why writing the addition `parsed` would break the edges naming it, if it would: the kind it declares (overview or
    genre) may not fit them, and a renamed addition leaves their item undeclared."""
    if renamed is not None:
        removal_error = _declaration_removal_error(entries, renamed)
        if removal_error:
            return removal_error
    from grow.curation.edges import find_edge_rules
    from grow.curation.rule_set import find_edge_kind_violations, known_kinds

    edges = list(find_edge_rules(parsed.key))
    kinds = known_kinds(entries, {item for e in edges for item in (e.item_id, e.target_item_id)})
    violations = find_edge_kind_violations(
        {**kinds, parsed.key: "overview" if parsed.values.get("is_overview") else "genre"}, edges
    )
    return violations[0].message if violations else None


def location_alias_pairs(entries: models.QuerySet) -> list[tuple[str, object]]:
    return list(entries.filter(list_name=LOCATION_ALIASES_LIST).values_list("key", "values__canonical_qid"))


def _check_location_alias_edit(entries: models.QuerySet, parsed: ParsedRow) -> None:
    pairs = location_alias_pairs(entries)
    try:
        validate_location_aliases([*pairs, (parsed.key, parsed.values["canonical_qid"])])
    except ValueError as e:
        raise RowConflict(str(e)) from e


PLACE_ANCHORINGS_LIST = "place_anchorings"
FROZEN_LISTS = {"regional_anchorings": "Frozen: use place_anchorings (#910)"}


def find_place_errors(entries: models.QuerySet, list_name: str, parsed: ParsedRow) -> dict[str, str]:
    """Why a row placing something on the region map is refused: no region map yet, an unknown place, or an overview
    where a genre is expected."""
    if list_name not in (PLACE_ANCHORINGS_LIST, SONG_ORIGINS_LIST, COMBINED_GENRE_TARGETS_LIST):
        return {}
    from grow.curation.place_anchoring import load_place_graph
    from grow.curation.rule_set import known_kinds

    row = to_row(list_name, parsed.key, parsed.values, parsed.reason)
    # A song with no origin names no place.
    if not row["place_id"]:
        return {}
    loaded = load_place_graph()
    if loaded is None:
        return {"place_id": "No region map imported yet"}
    if row["place_id"] not in loaded.graph:
        return {"place_id": f"Unknown place {row['place_id']}"}
    genres = {column: row[column] for column in ("item_id", "target_item_id") if row.get(column)}
    kinds = known_kinds(entries, genres.values())
    return {
        column: f"{item} is an overview: name a genre"
        for column, item in genres.items()
        if kinds.get(item) == "overview"
    }


MANUAL_OVERVIEW_ERROR = (
    "Regional overviews are derived, not declared: anchor the genre on its place in place_anchorings instead (#864)"
)


def find_manual_overview_errors(entries: models.QuerySet, list_name: str, parsed: ParsedRow) -> dict[str, str]:
    """Why a row would create a regional overview by hand; one already stored under the same key stays editable."""
    if list_name not in ("genre_additions", "overview_reclassifications"):
        return {}
    stored = entries.filter(list_name=list_name, key=parsed.key).first()
    if list_name == "overview_reclassifications":
        if stored is not None or not parsed.key.startswith("LOCAL:"):
            return {}
        return {
            "item_id": f"Only an existing Wikidata item can be reclassified as an overview. {MANUAL_OVERVIEW_ERROR}"
        }
    if stored is None and parsed.key.startswith(COMBINED_ID_PREFIX):
        return {"item_id": f"{COMBINED_ID_PREFIX}* ids are reserved for the combined genres Gold generates"}
    if parsed.values.get("is_overview"):
        return {} if stored is not None and stored.values.get("is_overview") else {"is_overview": MANUAL_OVERVIEW_ERROR}
    if stored is None and parsed.key.startswith(GENERATED_ID_PREFIXES):
        prefix = next(p for p in GENERATED_ID_PREFIXES if parsed.key.startswith(p))
        return {"item_id": f"{prefix}* ids are reserved for generated overviews. {MANUAL_OVERVIEW_ERROR}"}
    return {}


def check_upsert(
    entries: models.QuerySet,
    list_name: str,
    row: dict[str, Any],
    check_edges: bool = True,
    *,
    defer_location_alias_check: bool = False,
) -> tuple[ParsedRow, Any]:
    """Validates `row` for an upsert into `entries`: the parsed row, and the entry with its key to update, if any.

    Migrations pass `check_edges=False`: the edge table may not exist at their point in history."""
    if check_edges and list_name in FROZEN_LISTS:
        raise InvalidRow({"row": FROZEN_LISTS[list_name]})
    parsed = parse_row(list_name, row)
    lock_writes(entries, projects_names=list_name == "label_overrides")
    place_errors = find_place_errors(entries, list_name, parsed)
    if place_errors:
        raise InvalidRow(place_errors)
    overview_errors = find_manual_overview_errors(entries, list_name, parsed) if check_edges else {}
    if overview_errors:
        raise InvalidRow(overview_errors)
    conflict = find_exclusivity_conflict(entries, list_name, parsed.key)
    if conflict:
        raise InvalidRow(
            {
                CURATION_LISTS[list_name].key[
                    0
                ]: f"{parsed.key} is already in {conflict}; these lists are mutually exclusive"
            }
        )
    cycle = find_precedence_cycle(entries, list_name, parsed.key)
    if cycle:
        raise InvalidRow({CURATION_LISTS[list_name].key[0]: precedence_cycle_error(cycle)})
    pop_child_error = find_other_pop_child_error(entries, list_name, parsed.key)
    if pop_child_error:
        raise InvalidRow({CURATION_LISTS[list_name].key[-1]: pop_child_error})
    split_error = find_scene_split_error(entries, list_name, parsed)
    if split_error:
        raise InvalidRow({CURATION_LISTS[list_name].key[0]: split_error})
    umbrella_error = find_umbrella_leaf_error(list_name, parsed.key)
    if umbrella_error:
        raise InvalidRow({CURATION_LISTS[list_name].key[0]: umbrella_error})
    graph_error = find_graph_error(entries, list_name, parsed)
    if graph_error:
        raise InvalidRow({CURATION_LISTS[list_name].key[0]: graph_error})
    excluded_edge_error = find_excluded_edge_error(entries, list_name, parsed.key) if check_edges else None
    if excluded_edge_error:
        raise InvalidRow({CURATION_LISTS[list_name].key[0]: excluded_edge_error})
    reference_error = _find_excluded_reference_error(entries, list_name, parsed) if check_edges else None
    if reference_error:
        raise InvalidRow({CURATION_LISTS[list_name].key[0]: reference_error})
    entry = entries.filter(list_name=list_name, key=parsed.key).first()
    if list_name == LOCATION_ALIASES_LIST and not defer_location_alias_check:
        try:
            _check_location_alias_edit(entries.exclude(key=parsed.key), parsed)
        except RowConflict as e:
            raise InvalidRow({"canonical_qid": str(e)}) from e
    return parsed, entry


def check_edit(entries: models.QuerySet, list_name: str, row: dict[str, Any], exclude_pk: Any = None) -> ParsedRow:
    """Validates `row` for creating an entry in `entries`, or replacing the one at `exclude_pk`.

    Raises `InvalidRow` or `RowConflict`."""
    parsed = parse_row(list_name, row)
    lock_writes(entries, projects_names=list_name == "label_overrides")
    if entries.filter(list_name=list_name, key=parsed.key).exclude(pk=exclude_pk).exists():
        raise RowConflict(f"An entry with this key already exists in {list_name}")
    if list_name in FROZEN_LISTS:
        raise RowConflict(FROZEN_LISTS[list_name])
    place_errors = find_place_errors(entries, list_name, parsed)
    if place_errors:
        raise InvalidRow(place_errors)
    if list_name == LOCATION_ALIASES_LIST:
        _check_location_alias_edit(entries.exclude(pk=exclude_pk), parsed)
    conflict = find_exclusivity_conflict(entries, list_name, parsed.key, exclude_pk)
    if conflict:
        raise RowConflict(f"{parsed.key} is already in {conflict}; these lists are mutually exclusive")
    cycle = find_precedence_cycle(entries, list_name, parsed.key, exclude_pk)
    if cycle:
        raise RowConflict(precedence_cycle_error(cycle))
    pop_child_error = find_other_pop_child_error(entries, list_name, parsed.key, exclude_pk)
    if pop_child_error:
        raise RowConflict(pop_child_error)
    split_error = find_scene_split_error(entries, list_name, parsed, exclude_pk)
    if split_error:
        raise RowConflict(split_error)
    umbrella_error = find_umbrella_leaf_error(list_name, parsed.key)
    if umbrella_error:
        raise InvalidRow({CURATION_LISTS[list_name].key[0]: umbrella_error})
    graph_error = find_graph_error(entries, list_name, parsed, exclude_pk)
    if graph_error:
        raise RowConflict(graph_error)
    excluded_edge_error = find_excluded_edge_error(entries, list_name, parsed.key)
    if excluded_edge_error:
        raise RowConflict(excluded_edge_error)
    root_edge_error = find_root_edge_error(entries, list_name, parsed.key)
    if root_edge_error:
        raise RowConflict(root_edge_error)
    reference_error = _find_excluded_reference_error(entries, list_name, parsed, exclude_pk)
    if reference_error:
        raise RowConflict(reference_error)
    return parsed


def upsert_without_history(model: type[models.Model], list_name: str, row: dict[str, Any]) -> UpsertResult:
    """`CurationEntryManager.upsert` for migrations, whose historical models have neither the manager nor history."""
    entries = model.objects.all()
    parsed, entry = check_upsert(entries, list_name, row, check_edges=False)
    fields = {"values": parsed.values, "reason": parsed.reason}
    if entry is None:
        model.objects.create(list_name=list_name, key=parsed.key, **fields)
        return "created"
    if all(getattr(entry, k) == v for k, v in fields.items()):
        return "unchanged"
    entries.filter(pk=entry.pk).update(updated_on=timezone.now(), **fields)
    return "updated"


def import_csv_dir(
    directory: Path,
    upsert: Callable[[str, dict[str, Any]], UpsertResult],
    upsert_edge: Callable[[dict[str, Any]], UpsertResult],
    find_violations: Callable[[], list[str]],
) -> Counter[UpsertResult]:
    """Upserts each list from `<list_name>.csv` in `directory`, and the edges from `genre_edges.csv`, then raises
    on any rule-set violation `find_violations` reports. Returns the count of each upsert result."""
    results: Counter[UpsertResult] = Counter()
    sources: list[tuple[str, tuple[str, ...], Callable[[dict[str, Any]], UpsertResult]]] = [
        (list_name, curation_list.columns, lambda row, name=list_name: upsert(name, row))
        for list_name, curation_list in CURATION_LISTS.items()
    ]
    sources.append((EDGES_FILE, EDGE_COLUMNS, upsert_edge))
    for name, columns, upsert_row in sources:
        path = directory / f"{name}.csv"
        with path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            header = tuple(reader.fieldnames or ())
            if header != columns:
                raise ValueError(f"{path.name}: header {reader.fieldnames} != {list(columns)}")
            rows: Iterable[dict[str, Any]] = reader
            if name == LOCATION_ALIASES_LIST:
                batch = list(reader)
                validate_location_aliases((row["alias_qid"] or "", row["canonical_qid"]) for row in batch)
                rows = batch
            for line, row in enumerate(rows, start=2):
                try:
                    results[upsert_row(row)] += 1
                except InvalidRow as e:
                    raise ValueError(f"{path.name}:{line}: {e.errors}") from e
    violations = find_violations()
    if violations:
        raise ValueError("Imported rule set is invalid: " + "; ".join(violations))
    return results
