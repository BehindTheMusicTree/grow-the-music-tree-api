from collections import defaultdict
from typing import Any
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from the_music_tree_grow_contracts.curation_lists import IDENTITY_PERIODS_LIST

from grow.curation.edges import edge_field, edge_rules
from grow.curation.identity_registry import find_identity_registry_write_error
from grow.curation.origin_places import report_origin_places
from grow.curation.rows import InvalidRow, RowConflict, check_edit, lock_writes
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.curation.GenreEdgeRule import GenreEdgeRule


def _is_edge_item(item: dict[str, Any]) -> bool:
    return item.get("rule_id") is not None


def _rule_of(item: dict[str, Any]) -> GenreEdgeRule | None:
    """The edge rule a reported `rule_id` designates (a `decision_id`, else a uuid); none once an admin removed it."""
    rule = edge_rules().filter(decision_id=item["rule_id"]).first()
    if rule is not None:
        return rule
    try:
        rule_uuid = UUID(item["rule_id"])
    except ValueError:
        return None
    return edge_rules().filter(uuid=rule_uuid).first()


def _remap_edges(remaps: list[dict[str, Any]], review: list[dict[str, Any]]) -> int:
    """Rewrites the redirected ids of edge rules; a remap clashing with another rule goes to `review`."""
    by_rule: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for remap in remaps:
        rule = _rule_of(remap)
        if rule is not None:
            by_rule[rule.pk].append({**remap, "rule": rule})
    remapped = 0
    for rule_remaps in by_rule.values():
        rule = GenreEdgeRule.objects.get(pk=rule_remaps[0]["rule"].pk)
        applied = [r for r in rule_remaps if getattr(rule, edge_field(r["column"])) == r["from"]]
        if not applied:
            continue
        changes = {edge_field(r["column"]): r["to"] for r in applied}
        try:
            with transaction.atomic():
                GenreEdgeRule.objects.update_instance(rule, actor=None, keep_overview_placement=True, **changes)
        except ValidationError, InvalidRow:
            review += [
                {
                    "rule": rule,
                    "column": r["column"],
                    "item_id": r["from"],
                    "reason": CurationReviewItem.Reason.REDIRECT_CONFLICT,
                    "target": r["to"],
                }
                for r in applied
            ]
            continue
        remapped += len(applied)
    return remapped


@transaction.atomic
def apply_wikidata_resolutions(remaps: list[dict[str, Any]], review: list[dict[str, Any]]) -> dict[str, int]:
    """Rewrites each entry's redirected item ids (history actor null: the pipeline), then replaces the review items
    with `review` plus the remaps clashing with another entry; the region map's synthetic overview alerts are left
    alone. A remap whose entry or `from` id is gone is skipped: an admin already fixed it."""
    entries = CurationEntry.objects.all()
    lock_writes(entries, projects_names=any(r.get("list") == "label_overrides" for r in remaps))
    review = list(review)
    edge_remaps = [r for r in remaps if _is_edge_item(r)]
    remaps = [r for r in remaps if not _is_edge_item(r)]
    by_entry: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for remap in remaps:
        by_entry[remap["list"], remap["key"]].append(remap)
    remapped = _remap_edges(edge_remaps, review)
    # Periods first: an adopted overview addition can only be renamed once its period names the new id.
    periods_first = sorted(by_entry.items(), key=lambda item: item[0][0] != IDENTITY_PERIODS_LIST)
    for (list_name, key), entry_remaps in periods_first:
        entry = entries.filter(list_name=list_name, key=key).first()
        if entry is None:
            continue
        row = entry.row
        applied = [r for r in entry_remaps if row[r["column"]] == r["from"]]
        if not applied:
            continue
        row.update({r["column"]: r["to"] for r in applied})
        try:
            parsed = check_edit(entries, list_name, row, exclude_pk=entry.pk)
            if error := find_identity_registry_write_error(entries, list_name, parsed, entry.pk):
                raise RowConflict(error)
            # The overview label guard refuses a remap that clashes with another node: it goes to review too.
            CurationEntry.objects.update_instance(entry, actor=None, key=parsed.key, values=parsed.values)
        except InvalidRow, RowConflict:
            review += [
                {
                    "list": list_name,
                    "key": key,
                    "column": r["column"],
                    "item_id": r["from"],
                    "reason": CurationReviewItem.Reason.REDIRECT_CONFLICT,
                    "target": r["to"],
                }
                for r in applied
            ]
            continue
        remapped += len(applied)
    CurationReviewItem.objects.exclude(
        reason__in=(
            *CurationReviewItem.SYNTHETIC_OVERVIEW_REASONS,
            *CurationReviewItem.GENRE_ALIAS_REASONS,
            *CurationReviewItem.GRAPH_REASONS,
            *CurationReviewItem.PLACE_ANCHOR_REASONS,
            *CurationReviewItem.ORIGIN_PLACE_REASONS,
        )
    ).delete()
    review_items = [item for item in map(_review_item, review) if item is not None]
    CurationReviewItem.objects.bulk_create(review_items)
    report_origin_places()
    return {"remapped_count": remapped, "review_count": len(review_items)}


def _review_item(item: dict[str, Any]) -> CurationReviewItem | None:
    if "rule" in item or _is_edge_item(item):
        rule = item.get("rule") or _rule_of(item)
        if rule is None:
            return None
        return CurationReviewItem(
            rule=rule,
            column=item["column"],
            item_id=item["item_id"],
            reason=item["reason"],
            target_item_id=item.get("target"),
            evidence=item.get("evidence"),
        )
    return CurationReviewItem(
        list_name=item["list"],
        key=item["key"],
        column=item["column"],
        item_id=item["item_id"],
        reason=item["reason"],
        target_item_id=item.get("target"),
        evidence=item.get("evidence"),
    )
