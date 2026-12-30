"""The `tmtId` of a place: the permanent identity of a region, which outlives the key the pipeline builds it from.

The ID is stored in the place value. An edition keeps its retired places, so it holds every ID ever given. It is
minted from the first key of the place: two environments agree on it only when they rename places under the same
history.
"""

import re
from collections import defaultdict
from collections.abc import Collection, Mapping

from the_music_tree_grow_contracts import PlaceProblem

from grow.tmt_ids import fresh

TMT_ID_PREFIX = "tmtp_"
TMT_ID_PATTERN = re.compile(r"tmtp_[0-9a-hjkmnp-tv-z]{10}")
_NAMESPACE = "the-music-tree/place/"


def assign(current: Mapping[str, Mapping], changes: dict[str, dict], renames: Mapping[str, str]) -> None:
    """Hand over the IDs of the `renames` (source -> target), then mint those of the new active places of `changes`."""
    taken = {value["tmtId"] for value in current.values() if "tmtId" in value}
    for source, target in renames.items():
        changes[target]["tmtId"] = current[source]["tmtId"]
    for place_id in sorted(changes):
        value = changes[place_id]
        if value["status"] == "active" and "tmtId" not in value:
            value["tmtId"] = fresh(TMT_ID_PREFIX, _NAMESPACE, place_id, taken)


def moved(revisions: Mapping[str, tuple[Mapping | None, Mapping]]) -> dict[str, str]:
    """The places that took over an ID in these `(before, after)` revisions, each with the place that had it."""
    given = {
        before["tmtId"]: place_id
        for place_id, (before, after) in revisions.items()
        if before and "tmtId" in before and "tmtId" not in after
    }
    return {
        place_id: given[after["tmtId"]]
        for place_id, (before, after) in revisions.items()
        if after.get("tmtId") in given and "tmtId" not in (before or {})
    }


def problems(values: Mapping[str, Mapping]) -> list[PlaceProblem]:
    """An active place needs a well-formed ID, and no two places share one. A retired place may have none."""
    found = []
    holders: dict[str, list[str]] = defaultdict(list)
    for place_id, value in values.items():
        if "tmtId" not in value:
            if value.get("status") == "active":
                found.append(PlaceProblem("invalid_tmt_id", place_id, {}))
        elif isinstance(tmt_id := value["tmtId"], str) and TMT_ID_PATTERN.fullmatch(tmt_id):
            holders[tmt_id].append(place_id)
        else:
            found.append(PlaceProblem("invalid_tmt_id", place_id, {}))
    found.extend(
        PlaceProblem("duplicate_tmt_id", min(places), {"places": sorted(places)})
        for places in holders.values()
        if len(places) > 1
    )
    return found


def changed(
    before: Mapping[str, Mapping], after: Mapping[str, Mapping], touched: Collection[str]
) -> list[PlaceProblem]:
    """An ID stays on its place, unless the place redirects to the one that takes it over and had none."""
    holders = {tmt_id: place_id for place_id, value in after.items() if isinstance(tmt_id := value.get("tmtId"), str)}
    found = []
    for place_id in sorted(touched):
        tmt_id = before.get(place_id, {}).get("tmtId")
        value = after[place_id]
        if tmt_id is None or value.get("tmtId") == tmt_id:
            continue
        holder = holders.get(tmt_id)
        renamed = (
            "tmtId" not in value
            and holder is not None
            and value.get("replacedBy") == holder
            and "tmtId" not in before.get(holder, {})
        )
        if not renamed:
            found.append(PlaceProblem("tmt_id_changed", place_id, {"tmtId": tmt_id}))
    return found
