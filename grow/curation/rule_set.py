"""Invariants of the curated rule set as a whole, owned by the API: the pipeline reads them as given.

`find_rule_set_violations` checks a complete state (stored, or stored plus a candidate write). The write paths keep
only the violations touching their own items, so a clash already stored doesn't block an unrelated edit; the export
refuses any."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from django.db import models
from the_music_tree_genre_graph import scene_split_error
from the_music_tree_genre_kit.criteria.CriteriaTreeName import CriteriaTreeName
from the_music_tree_grow_contracts.curation_lists import (
    ADDITION_LISTS,
    COMBINED_ID_PREFIX,
    CURATION_LISTS,
    DECISION_ID_COLUMN,
    EXCLUSIVE_LISTS,
    GENERATED_ID_PREFIXES,
    GRAPH_LISTS,
    IDENTITY_PERIODS_LIST,
    ISO_3166_QIDS_LIST,
    ITEM_ID_COLUMNS,
    LOCATION_ALIASES_LIST,
    PRUNING_LISTS,
    validate_location_aliases,
)

from grow.curation.edges import Action, Relation
from grow.curation.identity import Resolution, chain_operations, resolve_pairs
from grow.curation.identity_registry import find_identity_registry_violation
from grow.curation.local_genres import (
    GENERATED_OVERVIEW_PREFIX,
    PIPELINE_ID_PREFIXES,
    ROOTS,
    is_declared_local_item,
    placed_items,
)
from grow.curation.rows import (
    KEY_SEPARATOR,
    POP_SIDE_LIST,
    SCENE_LIST,
    InvalidRow,
    ParsedRow,
    find_exclusivity_conflict,
    find_item_rules,
    find_other_pop_child_error,
    find_precedence_cycle,
    parse_row,
    precedence_cycle_error,
)
from grow.model.curation.GenreEdgeRule import GenreEdgeRule

LOCAL_PREFIX = "LOCAL:"

GLOBAL_GENRE_LISTS = ("global_roots", "forced_global_genres", "global_genre_scene")
"""Curation lists whose items are global genres, imported or not (the non-overview `genre_additions` too)."""

OVERVIEW_LISTS = ("overview_reclassifications", "regional_overview_types")
"""Curation lists whose keys are regional overviews (the `is_overview` `genre_additions` too)."""

ADDITIONS_LIST = "genre_additions"

TREE_REFERENCE_LISTS = frozenset(
    {
        "genre_precedence",
        "genre_disambiguation",
        "genre_disambiguation_context",
        "song_genre",
        "combined_genre_targets",
        "umbrella_stylistic_genres",
        "essential_songs",
        "summary_overrides",
        "global_genre_scene",
        "global_genre_pop_side",
        "global_roots",
        "overview_reclassifications",
        "genre_merges",
        "genre_additions",
        "synthetic_overview_resolutions",
    }
)
"""Lists a pruned genre breaks: the pipelines Silver or Gold stage fails the run on it, or the rule contradicts the
pruning (a merge rewrites the pruning lists too, an addition reintroduces the genre)."""

_REFERENCE_VALUE_COLUMNS = ("genre_item_id", "replacement_item_id", "target_item_id")
"""Value columns of `TREE_REFERENCE_LISTS` naming a genre, on top of the items in their keys."""
_REFERENCE_FIELDS = ("list_name", "key", *(f"values__{column}" for column in _REFERENCE_VALUE_COLUMNS))


def addition_keys(entries: models.QuerySet, *, overview: bool, items: Iterable[str] | None = None) -> set[str]:
    """Keys of the `genre_additions` rows that are (or are not) regional overviews."""
    rows = entries.filter(list_name=ADDITIONS_LIST)
    if items is not None:
        rows = rows.filter(key__in=set(items))
    return {key for key, values in rows.values_list("key", "values") if bool(values.get("is_overview")) is overview}


@dataclass(frozen=True)
class Violation:
    kind: str
    message: str
    items: frozenset[str]
    # The effective parent of a scene_split violation, so a scene write can tell the split's parent from its children.
    parent: str | None = None


def known_kinds(entries: models.QuerySet, items: Iterable[str]) -> dict[str, str]:
    """Item -> "genre" or "overview", for the items the reference graph or the curation says something about. An item
    absent from the result is unknown (not imported yet): kind checks let it pass, the pipeline's own checks apply."""
    from grow.genre_graph.service import reference_overview_flags

    items = set(items)
    if not items:
        return {}
    kinds = {i: "overview" if flag else "genre" for i, flag in reference_overview_flags(items).items()}
    listed = models.Q(list_name__in=(*GLOBAL_GENRE_LISTS, *OVERVIEW_LISTS, ADDITIONS_LIST), key__in=items)
    anchored = models.Q(list_name="regional_anchorings", values__overview_item_id__in=items)
    rows = list(entries.filter(listed | anchored).values_list("list_name", "key", "values"))
    kinds.update(dict.fromkeys(_global_genres(items, rows), "genre"))
    for list_name, key, values in rows:
        if list_name in OVERVIEW_LISTS or (list_name == ADDITIONS_LIST and bool(values.get("is_overview"))):
            kinds[key] = "overview"
        elif list_name == "regional_anchorings":
            kinds[values["overview_item_id"]] = "overview"
    kinds.update(dict.fromkeys((i for i in items if i.startswith(GENERATED_ID_PREFIXES)), "overview"))
    kinds.update(dict.fromkeys((i for i in items if i.startswith(COMBINED_ID_PREFIX)), "genre"))
    return kinds


def known_global_genres(entries: models.QuerySet, items: Iterable[str]) -> set[str]:
    """The items among `items` that are global genres, in the live tree or in a global curation list."""
    items = set(items)
    if not items:
        return set()
    listed = entries.filter(list_name__in=(*GLOBAL_GENRE_LISTS, ADDITIONS_LIST), key__in=items)
    return _global_genres(items, listed.values_list("list_name", "key", "values"))


def _global_genres(items: set[str], rows: Iterable[tuple[str, str, dict[str, Any]]]) -> set[str]:
    """`known_global_genres` over curation rows already read, as (list_name, key, values)."""
    from grow.model.criteria.children.genre.Genre import Genre

    genres = Genre.objects.filter(tree_name=CriteriaTreeName.GLOBAL, wikidata_id__in=items)
    return set(genres.values_list("wikidata_id", flat=True)) | {
        key
        for list_name, key, values in rows
        if list_name in GLOBAL_GENRE_LISTS or (list_name == ADDITIONS_LIST and not values.get("is_overview"))
    }


def _classification_asserts(edges: Iterable[GenreEdgeRule]) -> list[GenreEdgeRule]:
    return [e for e in edges if e.relation == Relation.CLASSIFICATION and e.action == Action.ASSERT]


def global_parent_map(entries: models.QuerySet, edges: Iterable[GenreEdgeRule]) -> dict[str, str]:
    """Item -> the global genre a classification assert places it under."""
    asserts = _classification_asserts(edges)
    global_ids = known_global_genres(entries, {e.target_item_id for e in asserts})
    return {e.item_id: e.target_item_id for e in asserts if e.target_item_id in global_ids}


def global_root_items(entries: models.QuerySet) -> set[str]:
    return set(entries.filter(list_name="global_roots").values_list("key", flat=True))


def find_root_parent_conflicts(
    roots: set[str], entries: models.QuerySet, edges: Iterable[GenreEdgeRule], *, kinds: dict[str, str] | None = None
) -> list[Violation]:
    """An accepted global root that a rule also classifies under a genre: it is a root or a child, not both."""
    asserts = [e for e in _classification_asserts(edges) if e.item_id in roots]
    if kinds is None:
        kinds = known_kinds(entries, {e.target_item_id for e in asserts})
    parented = sorted({e.item_id for e in asserts if kinds.get(e.target_item_id) != "overview"})
    return [
        Violation(
            "root_parent", f"{item} is an accepted global root and is also classified under a genre", frozenset({item})
        )
        for item in parented
    ]


def merge_keys(entries: models.QuerySet) -> models.QuerySet:
    """The stored keys of the merge list, unevaluated so a caller can read them within another query."""
    return entries.filter(list_name=MERGE_LIST).values_list("key", flat=True)


def _split_merge_keys(keys: Iterable[str]) -> list[tuple[str, str]]:
    return [(source, target) for source, target in (key.split(KEY_SEPARATOR, 1) for key in keys)]


def merge_pairs(entries: models.QuerySet) -> list[tuple[str, str]]:
    """Merge (source, target) pairs as stored, one read of the merge list."""
    return _split_merge_keys(merge_keys(entries))


def resolved_merges(entries: models.QuerySet) -> Resolution:
    """The effective identities of the stored merges (see `resolve_pairs`), from one read of the merge list."""
    return resolve_pairs(merge_pairs(entries))


def merged_overviews(entries: models.QuerySet) -> dict[str, str]:
    """Generated overview -> the identity it was merged into. The published region map keeps naming the generated
    overview until the next pipeline run."""
    return merged_overviews_from_keys(merge_keys(entries))


def merged_overviews_from_keys(keys: Iterable[str]) -> dict[str, str]:
    """`merged_overviews` of merge keys already read."""
    targets = resolve_pairs(_split_merge_keys(keys)).targets
    return {source: target for source, target in targets.items() if source.startswith(GENERATED_OVERVIEW_PREFIX)}


def resolvable_edges(edges: Iterable[GenreEdgeRule], resolution: Resolution) -> list[GenreEdgeRule]:
    """The edges whose two ends have an identity: an end that is an unresolved merge source has none."""
    return [e for e in edges if not {e.item_id, e.target_item_id} & resolution.unresolved]


def effective_items(resolution: Resolution, items: Iterable[str]) -> set[str]:
    """The items with their effective identities: a violation names the identity a merged source stands for."""
    items = set(items)
    return items | {resolution.targets.get(i, i) for i in items}


def scene_map(entries: models.QuerySet) -> dict[str, str]:
    """Scene key -> scene, as stored."""
    return dict(entries.filter(list_name=SCENE_LIST).values_list("key", "values__scene"))


def find_merge_conflict_violations(conflicts: Mapping[str, tuple[str, ...]]) -> list[Violation]:
    """A merge source with several targets: its identity is not defined, so the stored rows are reported."""
    return [
        Violation(
            "merge_conflict",
            f"genre_merges source {source} has several targets ({', '.join(found)})",
            frozenset({source, *found}),
        )
        for source, found in conflicts.items()
    ]


ParentPairs = set[tuple[str, str]]
"""The (item, global parent) placements of `global_parent_pairs`."""


def global_parent_pairs(
    entries: models.QuerySet, edges: Iterable[GenreEdgeRule], resolution: Resolution
) -> ParentPairs:
    """The (item, global parent) placements the classification asserts make, by effective identity. It reads the
    evidence of every placement, so a caller running several checks on the same edges computes it once.

    A placement under a merged source counts for its target, so the global evidence is read for both ends. A
    placement whose two ends are one identity is a self loop, reported by `find_effective_self_loops` instead."""
    targets = resolution.targets
    asserts = _classification_asserts(resolvable_edges(edges, resolution))
    global_ids = known_global_genres(
        entries,
        {e.target_item_id for e in asserts} | {targets.get(e.target_item_id, e.target_item_id) for e in asserts},
    )
    pairs = set()
    for e in asserts:
        parent = targets.get(e.target_item_id, e.target_item_id)
        if e.target_item_id not in global_ids and parent not in global_ids:
            continue
        item = targets.get(e.item_id, e.item_id)
        if item != parent:
            pairs.add((item, parent))
    return pairs


def find_effective_self_loops(edges: Iterable[GenreEdgeRule], resolution: Resolution) -> list[Violation]:
    """A classification whose two ends are one identity once merges apply, e.g. S -> T with S merged into T."""
    targets = resolution.targets
    return [
        Violation(
            "classification_cycle",
            f"Classification rules form the cycle {targets.get(e.item_id, e.item_id)} -> "
            f"{targets.get(e.item_id, e.item_id)}",
            frozenset({e.item_id, e.target_item_id}),
        )
        for e in _classification_asserts(resolvable_edges(edges, resolution))
        if e.item_id != e.target_item_id
        and targets.get(e.item_id, e.item_id) == targets.get(e.target_item_id, e.target_item_id)
    ]


def find_second_global_parents(pairs: ParentPairs) -> list[Violation]:
    """An item that classification asserts place under several global genres: a genre has at most one.

    Read by effective identity, so a merged source and its target are one genre."""
    parents: dict[str, set[str]] = {}
    for item, parent in pairs:
        parents.setdefault(item, set()).add(parent)
    return [
        Violation(
            "second_global_parent",
            f"{item} has several global parents ({', '.join(sorted(found))}); a genre has at most one",
            frozenset({item, *found}),
        )
        for item, found in sorted(parents.items())
        if len(found) > 1
    ]


def find_edge_kind_violations(kinds: dict[str, str], edges: Iterable[GenreEdgeRule]) -> list[Violation]:
    """A rule whose relation doesn't fit the kinds of its ends: derivations and influences link genres, and an
    overview is never classified under a genre."""
    violations = []
    for edge in edges:
        triplet = f"{edge.relation} {edge.item_id} -> {edge.target_item_id}"
        ends = (edge.item_id, edge.target_item_id)
        if edge.relation != Relation.CLASSIFICATION:
            violations.extend(
                Violation(
                    "local_kind", f"{item} is an overview, so it can't be an end of the {triplet} rule", frozenset(ends)
                )
                for item in ends
                if kinds.get(item) == "overview"
            )
        elif kinds.get(edge.item_id) == "overview" and kinds.get(edge.target_item_id) == "genre":
            violations.append(
                Violation(
                    "local_kind",
                    f"{edge.item_id} is an overview, and an overview is never classified under a genre ({triplet})",
                    frozenset(ends),
                )
            )
    return violations


def find_classification_cycles(edges: Iterable[GenreEdgeRule]) -> list[Violation]:
    """Cycles among the classification asserts as stored."""
    return _find_cycles((e.item_id, e.target_item_id) for e in _classification_asserts(edges))


def find_effective_classification_cycles(edges: Iterable[GenreEdgeRule], resolution: Resolution) -> list[Violation]:
    """Cycles once merges apply: a merge can close a loop that no stored rule closes on its own. A self pair is a
    self loop, reported by `find_effective_self_loops`."""
    targets = resolution.targets
    pairs = []
    for e in _classification_asserts(resolvable_edges(edges, resolution)):
        item, parent = targets.get(e.item_id, e.item_id), targets.get(e.target_item_id, e.target_item_id)
        if item != parent:
            pairs.append((item, parent))
    return _find_cycles(pairs)


def _find_cycles(pairs: Iterable[tuple[str, str]]) -> list[Violation]:
    parents: dict[str, set[str]] = {}
    for item, parent in pairs:
        parents.setdefault(item, set()).add(parent)
    violations, done = [], set()
    for start in sorted(parents):
        if start in done:
            continue
        # Iterative: a classification chain has no bounded depth.
        path, stack = [start], [iter(sorted(parents[start]))]
        while stack:
            parent = next(stack[-1], None)
            if parent is None:
                stack.pop()
                done.add(path.pop())
            elif parent in path:
                cycle = path[path.index(parent) :]
                violations.append(
                    Violation(
                        "classification_cycle",
                        "Classification rules form the cycle " + " -> ".join([*cycle, parent]),
                        frozenset(cycle),
                    )
                )
            elif parent not in done:
                path.append(parent)
                stack.append(iter(sorted(parents.get(parent, []))))
    return violations


def find_excluded_edge_conflicts(excluded: dict[str, str], edges: Iterable[GenreEdgeRule]) -> list[Violation]:
    """An edge placing an item that a pruning list excludes, or placing one under it: the rule can't apply to a
    pruned genre."""
    violations = []
    for edge in edges:
        if edge.action == Action.PROHIBIT:
            continue
        for item in dict.fromkeys((edge.item_id, edge.target_item_id)):
            if item in excluded:
                violations.append(
                    Violation(
                        "excluded_edge",
                        f"{item} is in {excluded[item]} but has the {edge.relation} rule "
                        f"{edge.item_id} -> {edge.target_item_id}",
                        frozenset({edge.item_id, item}),
                    )
                )
    return violations


def excluded_items(entries: models.QuerySet) -> dict[str, str]:
    return dict(entries.filter(list_name__in=PRUNING_LISTS).order_by("list_name").values_list("key", "list_name"))


def _excluded_reference_violations(
    excluded: Mapping[str, str], references: Iterable[tuple[str | None, ...]]
) -> list[Violation]:
    """`references` are `(list_name, key, *_REFERENCE_VALUE_COLUMNS)` of entries in `TREE_REFERENCE_LISTS`."""
    violations = []
    for list_name, key, *value_items in references:
        for item in dict.fromkeys((*key.split(KEY_SEPARATOR), *value_items)):
            if item and item in excluded:
                row = " / ".join(key.split(KEY_SEPARATOR))
                violations.append(
                    Violation(
                        "excluded_reference",
                        f"{item} is in {excluded[item]} but {list_name} still names it (rule {row}); "
                        "remove one of the two",
                        frozenset({item}),
                    )
                )
    return violations


def find_excluded_references(entries: models.QuerySet) -> list[Violation]:
    excluded = excluded_items(entries)
    references = entries.filter(list_name__in=TREE_REFERENCE_LISTS).order_by("list_name", "key")
    return _excluded_reference_violations(excluded, references.values_list(*_REFERENCE_FIELDS))


def find_excluded_reference_error(
    entries: models.QuerySet, list_name: str, parsed: ParsedRow, exclude_pk: Any = None
) -> str | None:
    """Why writing `parsed` would leave a list naming a pruned genre, whichever of the two rows comes second."""
    if list_name in PRUNING_LISTS:
        excluded = {parsed.key: list_name}
        rows = find_item_rules(entries.filter(list_name__in=TREE_REFERENCE_LISTS), parsed.key).exclude(pk=exclude_pk)
        references = rows.order_by("list_name", "key").values_list(*_REFERENCE_FIELDS)
    elif list_name in TREE_REFERENCE_LISTS:
        value_items = [parsed.values.get(column) for column in _REFERENCE_VALUE_COLUMNS]
        items = {*parsed.key.split(KEY_SEPARATOR), *value_items} - {None, ""}
        excluded = excluded_items(entries.filter(key__in=items))
        references = [(list_name, parsed.key, *value_items)]
    else:
        return None
    violations = _excluded_reference_violations(excluded, references)
    return violations[0].message if violations else None


def declared_additions(entries: models.QuerySet) -> set[str]:
    """Items the pipeline injects as synthetic nodes before it applies the edge rules."""
    return set(entries.filter(list_name__in=ADDITION_LISTS).values_list("key", flat=True))


def declared_edge_items(entries: models.QuerySet) -> set[str]:
    """The `LOCAL:` items an edge may name: the declared additions."""
    return declared_additions(entries)


def find_undeclared_local_edges(declared: set[str], edges: Iterable[GenreEdgeRule]) -> list[Violation]:
    """An edge naming a `LOCAL:` item that `genre_additions` does not declare: the pipeline drops such a
    rule silently, and fails the run once too many are dropped."""
    used = {item for e in edges for item in (e.item_id, e.target_item_id) if item.startswith(LOCAL_PREFIX)}
    return [
        Violation(
            "undeclared_local",
            f"{item} is used in an edge but declared in genre_additions",
            frozenset({item}),
        )
        for item in sorted(used - declared)
    ]


def find_unplaced_local_additions(additions: set[str], placed: set[str]) -> list[Violation]:
    """A global `LOCAL:` addition with neither a classification under a genre nor an accepted root entry: the
    pipeline cannot place the node, and Gold stops emitting it while grow still holds the genre."""
    return [
        Violation(
            "local_addition_unplaced",
            f"{item} is a non-overview genre_additions entry but has neither a global parent nor a global_roots entry",
            frozenset({item}),
        )
        for item in sorted(additions - placed)
        if is_declared_local_item(item)
    ]


GraphRow = tuple[str, str, dict[str, Any]]
"""A regional graph entry: its list, key and values."""

MERGE_LIST = "genre_merges"
OVERVIEW_COLUMNS = {"regional_anchorings": "overview_item_id", "regional_overview_types": "item_id"}


def graph_row_items(list_name: str, key: str, values: dict[str, Any]) -> dict[str, str]:
    """The item ids of a graph row by column, key columns included."""
    fields = {**dict(zip(CURATION_LISTS[list_name].key, key.split(KEY_SEPARATOR), strict=True)), **values}
    return {c: v for c, v in fields.items() if c in ITEM_ID_COLUMNS and v}


def _find_duplicate_decisions(rows: list[GraphRow]) -> list[Violation]:
    by_decision: dict[str, list[GraphRow]] = {}
    for row in rows:
        by_decision.setdefault(row[2].get(DECISION_ID_COLUMN, ""), []).append(row)
    return [
        Violation(
            "duplicate_decision",
            f"decision {decision} is used by {len(group)} entries: " + ", ".join(f"{n} {k}" for n, k, _ in group),
            frozenset(i for n, k, v in group for i in graph_row_items(n, k, v).values()),
        )
        for decision, group in sorted(by_decision.items())
        if decision and len(group) > 1
    ]


def _find_undeclared_graph_locals(rows: list[GraphRow], kinds: dict[str, str], additions: set[str]) -> list[Violation]:
    def local_items(list_name: str) -> set[str]:
        return {
            i
            for n, k, v in rows
            if n == list_name
            for i in graph_row_items(n, k, v).values()
            if i.startswith(LOCAL_PREFIX)
        }

    used = {
        i
        for n, k, v in rows
        if n not in (ADDITIONS_LIST, MERGE_LIST, "global_roots")
        for i in graph_row_items(n, k, v).values()
        if i.startswith(LOCAL_PREFIX)
    }
    violations = [
        Violation(
            "undeclared_local", f"{item} is used in a regional graph entry but not declared in genre_additions", {item}
        )
        for item in sorted(used - kinds.keys())
    ]
    # A merged generated node is Gold's own, which no list declares.
    merged_generated = {
        source
        for n, k, v in rows
        if n == MERGE_LIST
        for source in [k.split(KEY_SEPARATOR)[0]]
        if source.startswith(PIPELINE_ID_PREFIXES)
    }
    # A merge or a root names global nodes, which genre_additions declares like any other local item.
    for list_name, usage in ((MERGE_LIST, "a genre merge"), ("global_roots", "the global roots")):
        violations += [
            Violation(
                "undeclared_local",
                f"{item} is used in {usage} but not declared in genre_additions",
                frozenset({item}),
            )
            for item in sorted(local_items(list_name) - kinds.keys() - additions - merged_generated)
        ]
    return violations


def _find_local_kind_violations(rows: list[GraphRow], kinds: dict[str, str]) -> list[Violation]:
    violations = []
    for list_name, key, values in rows:
        column = OVERVIEW_COLUMNS.get(list_name)
        if column is None:
            continue
        item = graph_row_items(list_name, key, values).get(column)
        if item in kinds and kinds[item] != "overview":
            violations.append(
                Violation(
                    "local_kind",
                    f"{item} is declared as a {kinds[item]} but is the {column} of {list_name} {key}: "
                    "it must be an overview",
                    frozenset({item}),
                )
            )
    return violations


def find_graph_violations(rows: list[GraphRow], additions: set[str]) -> list[Violation]:
    """Invariants of the regional graph decisions together. Grow can't check that a QID exists nor the global
    state, which the pipeline computes: the pipeline and the genre kit's `GenreGraph` reject unknown QIDs and
    classification cycles. `additions` are the items the addition lists declare."""
    kinds = {k: ("overview" if v.get("is_overview") else "genre") for n, k, v in rows if n == ADDITIONS_LIST}
    return [
        *_find_duplicate_decisions(rows),
        *_find_undeclared_graph_locals(rows, kinds, additions),
        *_find_local_kind_violations(rows, kinds),
        *_find_replacement_donors(rows),
    ]


def _find_replacement_donors(rows: list[GraphRow]) -> list[Violation]:
    """A replacement hands its effective target the stable id of one donor: a second donor for the same effective
    target has no id to take, whether it merges into it directly or through a chain. A replacement followed by a merge
    in its chain does not hand its id on at all, so it is refused rather than recorded as a replacement."""
    pairs: list[tuple[str, str]] = []
    links: dict[str, tuple[str, str | None]] = {}
    for list_name, key, values in rows:
        if list_name == MERGE_LIST:
            source, target = key.split(KEY_SEPARATOR, 1)
            pairs.append((source, target))
            links[source] = (target, values.get("operation"))
    targets = resolve_pairs(pairs).targets
    donors: dict[str, list[str]] = {}
    violations: list[Violation] = []
    for list_name, key, values in rows:
        if list_name == MERGE_LIST and values.get("operation") == "replace":
            source, target = key.split(KEY_SEPARATOR, 1)
            if source not in targets:
                continue
            if any(operation != "replace" for operation in chain_operations(source, links, targets[source])):
                violations.append(
                    Violation(
                        "merge_replacement_chain",
                        f"genre_merges replacement {source} is followed by a merge in its chain to {targets[source]}",
                        frozenset({source, target}),
                    )
                )
            donors.setdefault(targets[source], []).append(source)
    violations.extend(
        Violation(
            "merge_replacement_donors",
            f"genre_merges replacements of {target} have several donors ({', '.join(sorted(sources))})",
            frozenset({target, *sources}),
        )
        for target, sources in sorted(donors.items())
        if len(sources) > 1
    )
    return violations


def scene_violations(scenes: dict[str, str], pairs: ParentPairs, resolution: Resolution) -> list[Violation]:
    """Scene conflicts and scene splits by effective identity. `scenes` maps the raw scene keys to their scenes.

    A merged source stands for its target: its scene and its placements count for the target. A split is checked
    on the effective children of each parent, so a scene merged into a child of a split is not a stray child.
    An identity with several scenes has none to check a split with, so its split is left to its scene conflict, and
    an unresolved source has no identity at all."""
    targets = resolution.targets
    keys_by_identity: dict[str, set[str]] = {}
    scenes_by_identity: dict[str, set[str]] = {}
    for key, scene in scenes.items():
        if key in resolution.unresolved:
            continue
        identity = targets.get(key, key)
        keys_by_identity.setdefault(identity, set()).add(key)
        scenes_by_identity.setdefault(identity, set()).add(scene)
    violations = [
        Violation(
            "scene_conflict",
            f"{identity} takes several scenes through genre merges ({', '.join(sorted(found))}); a genre has one",
            frozenset(keys_by_identity[identity] | {identity}),
        )
        for identity, found in sorted(scenes_by_identity.items())
        if len(found) > 1
    ]
    conflicted = {identity for identity, found in scenes_by_identity.items() if len(found) > 1}
    identity_scene = {
        identity: min(found) for identity, found in scenes_by_identity.items() if identity not in conflicted
    }
    children: dict[str, set[str]] = {}
    for item, parent in pairs:
        if item not in conflicted:
            children.setdefault(parent, set()).add(item)
    for parent in sorted(children):
        # Only curated placements are visible here, so a scene may still be missing; Gold checks the complete graph.
        scenes_of_children = {child: identity_scene.get(child) for child in children[parent]}
        message = scene_split_error(parent, scenes_of_children, complete=False)
        if message:
            violations.append(Violation("scene_split", message, frozenset({parent, *children[parent]}), parent))
    return violations


def find_merge_cycle_violations(looping: set[str]) -> list[Violation]:
    if not looping:
        return []
    return [
        Violation(
            "merge_cycle",
            f"genre_merges has a merge cycle through {', '.join(sorted(looping))}",
            frozenset(looping),
        )
    ]


def find_iso_3166_qid_violations(entries: models.QuerySet) -> list[Violation]:
    """Each stored ISO 3166 row re-read through `parse_row`, so a row written outside the API cannot reach the export."""
    violations: list[Violation] = []
    for key, values, reason in (
        entries.filter(list_name=ISO_3166_QIDS_LIST).order_by("key").values_list("key", "values", "reason")
    ):
        if not isinstance(values, dict) or set(values) != {"decision", "wikidata_id"}:
            violations.append(
                Violation(ISO_3166_QIDS_LIST, f"ISO 3166 code {key}: expected only decision and wikidata_id", {key})
            )
            continue
        try:
            # parse_row normalizes null to "" on write, but the export emits stored values unchanged.
            if values["wikidata_id"] is None:
                raise InvalidRow({"wikidata_id": "Must be a string"})
            parse_row(ISO_3166_QIDS_LIST, {"code": key, **values, "reason": reason})
        except InvalidRow as e:
            violations.append(Violation(ISO_3166_QIDS_LIST, f"ISO 3166 code {key}: {e.errors}", {key}))
    return violations


def find_location_alias_violations(entries: models.QuerySet) -> list[Violation]:
    pairs: list[tuple[str, object]] = []
    violations: list[Violation] = []
    entries = entries.filter(list_name=LOCATION_ALIASES_LIST).order_by("key")
    for key, values, reason in entries.values_list("key", "values", "reason"):
        if not isinstance(values, dict) or set(values) != {"canonical_qid"}:
            violations.append(
                Violation(LOCATION_ALIASES_LIST, f"Location alias {key}: expected only canonical_qid in values", {key})
            )
            continue
        try:
            parse_row(
                LOCATION_ALIASES_LIST, {"alias_qid": key, "canonical_qid": values["canonical_qid"], "reason": reason}
            )
        except InvalidRow as e:
            violations.append(Violation(LOCATION_ALIASES_LIST, f"Location alias {key}: {e.errors}", {key}))
            continue
        pairs.append((key, values["canonical_qid"]))
    try:
        validate_location_aliases(pairs)
    except ValueError as e:
        violations.append(Violation(LOCATION_ALIASES_LIST, str(e), frozenset(alias for alias, _ in pairs)))
    return violations


def find_identity_registry_violations(entries: models.QuerySet) -> list[Violation]:
    error = find_identity_registry_violation(entries)
    if error is None:
        return []
    keys = entries.filter(list_name=IDENTITY_PERIODS_LIST).values_list("key", flat=True)
    return [Violation("identity_registry", error, frozenset(keys))]


def find_rule_set_violations(entries: models.QuerySet, edges: Iterable[GenreEdgeRule]) -> list[Violation]:
    """Every invariant the stored curation entries and `edges` break together, in a stable order.

    The umbrella-leaf check reads the live Genre tree, itself built from the export, so it stays on the write path:
    gating the export on it could leave no way to publish a fresh tree."""
    edges = list(edges)
    violations: list[Violation] = []
    lists_by_item: dict[str, list[str]] = {}
    for list_name, key in entries.filter(list_name__in=EXCLUSIVE_LISTS).order_by("key").values_list("list_name", "key"):
        lists_by_item.setdefault(key, []).append(list_name)
    for key, list_names in lists_by_item.items():
        if len(list_names) > 1:
            violations.append(
                Violation(
                    "exclusivity",
                    f"{key} is in {' and '.join(sorted(list_names))}; these lists are mutually exclusive",
                    {key},
                )
            )
    for key in entries.filter(list_name="genre_precedence").order_by("key").values_list("key", flat=True):
        cycle = find_precedence_cycle(entries, "genre_precedence", key)
        if cycle:
            violations.append(Violation("precedence_cycle", precedence_cycle_error(cycle), frozenset(cycle)))
    for key in entries.filter(list_name=POP_SIDE_LIST).order_by("key").values_list("key", flat=True):
        message = find_other_pop_child_error(entries, POP_SIDE_LIST, key)
        if message:
            violations.append(Violation("pop_child", message, set(key.split("\t"))))
    resolution = resolve_pairs(merge_pairs(entries))
    violations += find_merge_conflict_violations(resolution.conflicts)
    violations += find_merge_cycle_violations(resolution.looping)
    violations += find_effective_self_loops(edges, resolution)
    pairs = global_parent_pairs(entries, edges, resolution)
    violations += scene_violations(scene_map(entries), pairs, resolution)
    violations += find_second_global_parents(pairs)
    violations += find_classification_cycles(edges)
    violations += find_effective_classification_cycles(edges, resolution)
    kinds = known_kinds(entries, {item for e in edges for item in (e.item_id, e.target_item_id)})
    violations += find_edge_kind_violations(kinds, edges)
    violations += find_root_parent_conflicts(global_root_items(entries), entries, edges)
    violations += find_excluded_edge_conflicts(excluded_items(entries), edges)
    violations += find_excluded_references(entries)
    violations += find_undeclared_local_edges(declared_edge_items(entries), edges)
    violations += find_unplaced_local_additions(
        addition_keys(entries, overview=False),
        placed_items({ROOTS: global_root_items(entries)}, edges),
    )
    violations += find_location_alias_violations(entries)
    violations += find_identity_registry_violations(entries)
    violations += find_iso_3166_qid_violations(entries)
    graph_rows = entries.filter(list_name__in=GRAPH_LISTS).order_by("list_name", "key")
    violations += find_graph_violations(
        [(e.list_name, e.key, e.values) for e in graph_rows], declared_additions(entries)
    )
    # The raw and the effective cycle checks report an unchanged cycle identically: one report is enough.
    unique: dict[tuple[str, str], Violation] = {}
    for v in violations:
        unique.setdefault((v.kind, v.message), Violation(v.kind, v.message, frozenset(v.items), v.parent))
    return list(unique.values())


def involving(violations: Iterable[Violation], items: Iterable[str]) -> list[Violation]:
    """The violations touching any of `items`."""
    items = set(items)
    return [v for v in violations if v.items & items]


def find_stored_violations() -> list[Violation]:
    """The violations of the canonical entries and edges as stored."""
    from grow.curation.edges import edge_rules
    from grow.model.curation.CurationEntry import CurationEntry

    return find_rule_set_violations(CurationEntry.objects.all(), edge_rules())
