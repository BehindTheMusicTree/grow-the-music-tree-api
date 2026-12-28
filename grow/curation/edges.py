from typing import TYPE_CHECKING, Any

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from the_music_tree_grow_contracts.curation_lists import (
    ADDITION_LISTS,
    EDGE_ACTIONS,
    EDGE_COLUMNS,
    EDGE_RELATIONS,
    PRUNING_LISTS,
)

from grow.curation.rows import InvalidRow, UpsertResult
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.GenreEdgeRule import GenreEdgeRule

if TYPE_CHECKING:
    from grow.curation.identity import Resolution
    from grow.curation.rule_set import ParentPairs

Relation = GenreEdgeRule.Relation
Action = GenreEdgeRule.Action

RULE_ITEM_COLUMNS = ("item_id", "target_item_id")

GENRE_UNDER_OVERVIEW_CLOSED = (
    "A genre is not classified under an overview by hand: anchor it on its place in place_anchorings instead (#622)"
)


def edge_rules() -> models.QuerySet[GenreEdgeRule]:
    return GenreEdgeRule.objects.all()


def classification_asserts() -> models.QuerySet[GenreEdgeRule]:
    return edge_rules().filter(relation=Relation.CLASSIFICATION, action=Action.ASSERT)


def global_parents(exclude_pk: Any = None) -> dict[str, str]:
    """Item -> its curated global parent."""
    from grow.curation.rule_set import global_parent_map

    entries = CurationEntry.objects.all()
    return global_parent_map(entries, classification_asserts().exclude(pk=exclude_pk))


def find_edge_scene_split_error(item_id: str, target_item_id: str, exclude_pk: Any = None) -> str | None:
    """Why placing `item_id` directly under `target_item_id` would break a scene split, if it would."""
    from grow.curation.rule_set import global_parent_pairs, resolved_merges

    entries = CurationEntry.objects.all()
    candidate = GenreEdgeRule(
        relation=Relation.CLASSIFICATION,
        item_id=item_id,
        target_item_id=target_item_id,
        action=Action.ASSERT,
    )
    resolution = resolved_merges(entries)
    edges = [*classification_asserts().exclude(pk=exclude_pk), candidate]
    return _scene_split_error(item_id, target_item_id, global_parent_pairs(entries, edges, resolution), resolution)


def _scene_split_error(item_id: str, target_item_id: str, pairs: ParentPairs, resolution: Resolution) -> str | None:
    """`find_edge_scene_split_error` over placements already read; `pairs` includes the candidate's."""
    from grow.curation.rule_set import effective_items, scene_map, scene_violations

    violations = scene_violations(scene_map(CurationEntry.objects.all()), pairs, resolution)
    item_ids = effective_items(resolution, {item_id})
    target_ids = effective_items(resolution, {target_item_id})

    def involved(violation) -> bool:
        # A scene conflict is not a placement's to repair. A split the item is a child of, or the split the item is
        # placed under; a stored split it only parents is not.
        if violation.parent is None:
            return False
        return bool(violation.items & (item_ids - {violation.parent})) or violation.parent in target_ids

    hits = [v for v in violations if involved(v)]
    return hits[0].message if hits else None


def find_edge_rules(item_id: str) -> models.QuerySet[GenreEdgeRule]:
    """Edges having `item_id` as their item or their target."""
    return edge_rules().filter(Q(item_id=item_id) | Q(target_item_id=item_id))


def find_edge_parent_rule(item_id: str) -> GenreEdgeRule | None:
    """The rule placing `item_id` under a global genre, if any."""
    from grow.curation.rule_set import known_global_genres

    rules = list(classification_asserts().filter(item_id=item_id).order_by("target_item_id"))
    global_ids = known_global_genres(CurationEntry.objects.all(), {r.target_item_id for r in rules})
    return next((r for r in rules if r.target_item_id in global_ids), None)


def edge_csv_row(rule: GenreEdgeRule) -> dict[str, str]:
    """The rule as a `genre_edges.csv` row."""
    return {column: getattr(rule, column) for column in EDGE_COLUMNS}


def edge_field(column: str) -> str:
    """The `GenreEdgeRule` field a pipeline-reported column refers to."""
    if column not in RULE_ITEM_COLUMNS:
        raise InvalidRow({"column": f"{column} is not an item column of a genre edge"})
    return column


def upsert_edge_row(row: dict[str, Any]) -> UpsertResult:
    """Upserts a `genre_edges.csv` row as a canonical rule, recording history. Raises `InvalidRow`."""
    try:
        return GenreEdgeRule.objects.upsert(
            row["relation"],
            row["item_id"],
            row["target_item_id"],
            action=row["action"],
            reason=row["reason"],
            decision_id=row["decision_id"] or None,
            keep_overview_placement=True,
        )
    except ValidationError as e:
        errors = e.message_dict if hasattr(e, "error_dict") else {"edge": e.messages}
        raise InvalidRow({field: "; ".join(messages) for field, messages in errors.items()}) from e


def overview_placement_error(relation: str, item_id: str, target_item_id: str, action: str) -> str | None:
    """Why a manual classification assert under a known overview is refused, if any.

    A target of unknown kind (not imported yet) passes, as in the other kind checks."""
    from grow.curation.rule_set import LOCAL_PREFIX, known_kinds

    if relation != Relation.CLASSIFICATION or action != Action.ASSERT:
        return None
    kinds = known_kinds(CurationEntry.objects.all(), {item_id, target_item_id})
    if kinds.get(target_item_id) != "overview":
        return None
    if kinds.get(item_id) == "overview":
        # `tradition_placement_overrides` only takes Wikidata ids.
        pin = "" if item_id.startswith(LOCAL_PREFIX) else "pin it to its place in tradition_placement_overrides or "
        return f"An overview is not classified under another overview by hand: {pin}correct the place hierarchy (#992)"
    return GENRE_UNDER_OVERVIEW_CLOSED


def keeps_overview_placement(stored: GenreEdgeRule, item_id: str, known_overviews: frozenset[str]) -> bool:
    """Whether rewriting `stored` onto `item_id` only carries over a placement under an overview.

    An `item_id` of unknown kind takes the stored item's: a replacement target may not be imported yet.
    `known_overviews` names ids the caller knows are overviews, ahead of the stored graph."""
    from grow.curation.rule_set import known_kinds

    if stored.relation != Relation.CLASSIFICATION or stored.action != Action.ASSERT:
        return False
    kinds = known_kinds(CurationEntry.objects.all(), {stored.item_id, stored.target_item_id, item_id})
    if kinds.get(stored.target_item_id) != "overview":
        return False
    if item_id in known_overviews:
        return True
    return kinds.get(stored.item_id) != "overview" or kinds.get(item_id) != "genre"


def find_edge_candidate_error(
    relation: str, item_id: str, target_item_id: str, action: str, exclude_pk: Any = None
) -> tuple[str, str] | None:
    """The `(field, message)` of the first rule-set violation a rule would add to the stored edges, if any."""
    from grow.curation.rule_set import (
        LOCAL_PREFIX,
        effective_items,
        find_classification_cycles,
        find_edge_kind_violations,
        find_effective_classification_cycles,
        find_effective_self_loops,
        find_excluded_edge_conflicts,
        find_root_parent_conflicts,
        find_second_global_parents,
        find_undeclared_local_edges,
        global_parent_pairs,
        involving,
        known_kinds,
        resolved_merges,
    )

    if relation not in EDGE_RELATIONS:
        return "relation", "Unknown relation"
    if action not in EDGE_ACTIONS:
        return "action", "Unknown action"
    candidate = GenreEdgeRule(relation=relation, item_id=item_id, target_item_id=target_item_id, action=action)
    entries = CurationEntry.objects.all()
    items = {item_id, target_item_id}
    kinds = known_kinds(entries, items)
    kind_violations = find_edge_kind_violations(kinds, [candidate])
    if kind_violations:
        return "target_item_id", kind_violations[0].message
    if relation == Relation.CLASSIFICATION and action == Action.ASSERT:
        resolution = resolved_merges(entries)
        item_ids = effective_items(resolution, {item_id})
        # Named rows: the checks read only these columns, and building thousands of model instances dominated a write.
        stored = classification_asserts().exclude(pk=exclude_pk)
        edges: list[Any] = [
            *stored.values_list("relation", "action", "item_id", "target_item_id", named=True),
            candidate,
        ]
        pairs = global_parent_pairs(entries, edges, resolution)
        violations = involving(find_second_global_parents(pairs), item_ids)
        violations += involving(find_classification_cycles(edges), {item_id})
        if resolution.targets or resolution.unresolved:
            violations += involving(find_effective_classification_cycles(edges, resolution), item_ids)
        violations += involving(find_effective_self_loops(edges, resolution), {item_id})
        if violations:
            return "target_item_id", violations[0].message
        if kinds.get(target_item_id) != "overview":
            split_error = _scene_split_error(item_id, target_item_id, pairs, resolution)
            if split_error:
                return "target_item_id", split_error
    if action == Action.PROHIBIT and not any(item.startswith(LOCAL_PREFIX) for item in items):
        return None
    rows = list(
        entries.filter(key__in=items, list_name__in={"global_roots", *PRUNING_LISTS, *ADDITION_LISTS}).values_list(
            "key", "list_name"
        )
    )
    roots = {key for key, name in rows if name == "global_roots"}
    excluded = {key: name for key, name in rows if name in PRUNING_LISTS}
    declared = {key for key, name in rows if name in ADDITION_LISTS}
    violations = find_root_parent_conflicts(roots, entries, [candidate], kinds=kinds)
    violations += find_excluded_edge_conflicts(excluded, [candidate])
    violations += involving(find_undeclared_local_edges(declared, [candidate]), items)
    return ("item_id", violations[0].message) if violations else None
