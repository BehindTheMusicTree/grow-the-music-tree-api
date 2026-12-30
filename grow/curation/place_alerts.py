"""The review items grow recomputes from the curated places and what they resolve to."""

from collections import defaultdict

from grow.curation.origin_places import report_origin_places
from grow.curation.place_anchoring import report_place_anchors
from grow.curation.place_graph import load_place_graph
from grow.curation.place_ids import KEY_SEPARATOR, place_of, resolve_places, winners
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationReviewItem import CurationReviewItem

COMBINED_GENRE_TARGETS_LIST = "combined_genre_targets"


def report_place_conflicts() -> None:
    """Replaces the alerts for combined genre targets set aside: another row of the genre resolves to the same place
    with another target, and that one wins."""
    CurationReviewItem.objects.filter(reason__in=CurationReviewItem.PLACE_CONFLICT_REASONS).delete()
    rows = CurationEntry.objects.filter(list_name=COMBINED_GENRE_TARGETS_LIST).order_by("key")
    targets = {key: values["target_item_id"] for key, values in rows.values_list("key", "values")}
    by_item: dict[str, dict[str, str]] = defaultdict(dict)
    for key in targets:
        by_item[key.split(KEY_SEPARATOR)[0]][key] = place_of(key)
    resolved = resolve_places(place for places in by_item.values() for place in places.values())
    alerts = []
    for item_id, places in by_item.items():
        kept = winners(places, resolved)
        for key, place_id in places.items():
            kept_key = kept[resolved[place_id].effective(place_id)]
            if targets[key] != targets[kept_key]:
                alerts.append(
                    CurationReviewItem(
                        list_name=COMBINED_GENRE_TARGETS_LIST,
                        key=key,
                        column="item_id",
                        item_id=item_id,
                        reason=CurationReviewItem.Reason.PLACE_REDIRECT_CONFLICT,
                        evidence={"placeId": place_id, "keptKey": kept_key},
                    )
                )
    CurationReviewItem.objects.bulk_create(alerts)


def refresh_place_alerts() -> None:
    """Every alert that depends on how curated places resolve. Call under the curation write lock."""
    report_place_anchors(load_place_graph())
    report_origin_places()
    report_place_conflicts()
