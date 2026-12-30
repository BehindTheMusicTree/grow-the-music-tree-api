"""Rules of the `place` object type, published by the pipeline (`places` domain).

Publication metadata stays in the edition; the place contract only sees the facts. The current edition's
retirements and flattened redirects are also projected for readers.
"""

from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import replace

from the_music_tree_grow_contracts import PlaceProblem, place_problems

from grow.curation.place_alerts import refresh_place_alerts
from grow.curation.rows import lock_writes
from grow.genre_graph.models import GenreLocation
from grow.genre_graph.projection_rows import sync_projection
from grow.model.curation.CurationEntry import CurationEntry
from grow.reference import place_tmt_ids
from grow.reference.models import PlaceRedirect

ACTIVE = "active"
RETIRED = "retired"
# Stored only: the contract's rules know nothing of the publication status.
STORED_ONLY_FIELDS = ("status", "replacedBy", "retirementReason", "tmtId")


def retirement(target: str | None, reason: str) -> dict:
    return {"status": RETIRED, "replacedBy": target, "retirementReason": reason}


def validate(values: Mapping[str, Mapping], validated: Mapping[str, Mapping]) -> list[PlaceProblem]:
    """Every problem of the complete set of stored places, the contract's rules included.

    A value that is the very object of `validated` (the current edition, checked under the same rules) keeps its shape.
    """
    problems = []
    places = {}
    retired = set()
    unchanged = set()
    stubs = set()
    for place_id, value in values.items():
        status = value.get("status")
        if status not in (ACTIVE, RETIRED):
            problems.append(PlaceProblem("invalid_place", place_id, {"field": "status"}))
            continue
        facts = {key: field for key, field in value.items() if key not in STORED_ONLY_FIELDS}
        if status == RETIRED:
            if not facts:
                stubs.add(place_id)
                continue
            retired.add(place_id)
        if validated.get(place_id) is value:
            unchanged.add(place_id)
        places[place_id] = facts
    problems.extend(
        replace(problem, code="retired_place")
        if problem.code == "unknown_place" and problem.details["placeId"] in stubs
        else problem
        for problem in place_problems(places, retired, shape_checked=unchanged)
    )
    _, redirect_problems = _resolve_retirements(values)
    return sorted([*problems, *redirect_problems, *place_tmt_ids.problems(values)], key=lambda p: (p.place_id, p.code))


def _resolve_retirements(values: Mapping[str, Mapping]) -> tuple[dict[str, str | None], list[PlaceProblem]]:
    targets: dict[str, str | None] = {
        place_id: value.get("replacedBy") for place_id, value in values.items() if value.get("status") == RETIRED
    }
    resolved: dict[str, str | None] = {}
    invalid: set[str] = set()
    problems = []
    for old_id in targets:
        path: dict[str, int] = {}
        target: str | None = old_id
        while target is not None and target in targets and target not in resolved and target not in invalid:
            if target in path:
                cycle = sorted(place_id for place_id, index in path.items() if index >= path[target])
                problems.append(PlaceProblem("redirect_cycle", cycle[0], {"places": cycle}))
                invalid.update(path)
                break
            path[target] = len(path)
            target = targets[target]
        if target is not None and target not in values:
            problems.append(PlaceProblem("redirect_target_missing", next(reversed(path)), {"replacedBy": target}))
            invalid.update(path)
        elif target in invalid:
            invalid.update(path)
        else:
            final = resolved.get(target, target) if target is not None else None
            resolved.update(dict.fromkeys(path, final))
    return resolved, problems


def lost_facts(
    before: Mapping[str, Mapping], after: Mapping[str, Mapping], touched: Collection[str]
) -> list[PlaceProblem]:
    return [
        PlaceProblem("invalid_place", place_id, {"field": "facts"})
        for place_id in sorted(touched)
        if set(before.get(place_id, {})).difference(STORED_ONLY_FIELDS)
        and not set(after[place_id]).difference(STORED_ONLY_FIELDS)
    ]


def cited_retirements(before: Mapping[str, Mapping], after: Mapping[str, Mapping]) -> list[PlaceProblem]:
    """A cited ID that used to resolve to an active place must continue to resolve."""
    previous, _ = _resolve_retirements(before)
    current, problems = _resolve_retirements(after)
    if problems:
        return []  # The candidate's redirects are already invalid.
    retiring = sorted(
        place_id
        for place_id, target in current.items()
        if target is None and (previous.get(place_id) is not None or before.get(place_id, {}).get("status") == ACTIVE)
    )
    if not retiring:
        return []
    cited: dict[str, list[str]] = defaultdict(list)
    for place_id, genre_id in GenreLocation.objects.filter(place_id__in=retiring).values_list("place_id", "genre_id"):
        cited[place_id].append(str(genre_id))
    return [
        PlaceProblem("place_cited_by_genre", place_id, {"genres": sorted(cited[place_id])})
        for place_id in retiring
        if cited[place_id]
    ]


def project_redirects(values: Mapping[str, Mapping]) -> None:
    """Sync the flattened redirects under the publication's ReferenceState lock."""
    resolved, problems = _resolve_retirements(values)
    if problems:
        raise ValueError("Cannot project an invalid set of place redirects")
    desired = {
        old_id: (target, values[old_id].get("retirementReason", "Retired before reasons were recorded"))
        for old_id, target in resolved.items()
    }
    rows = PlaceRedirect.objects.all()
    if desired == {
        old_id: (target, reason) for old_id, target, reason in rows.values_list("old_id", "place_id", "reason")
    }:
        return
    # Curation writes validate against the redirects: they wait for this publication.
    lock_writes(CurationEntry.objects.all())
    lock_writes(rows)
    sync_projection(
        PlaceRedirect.objects,
        (PlaceRedirect(old_id=old_id, place_id=target, reason=reason) for old_id, (target, reason) in desired.items()),
        key=("old_id",),
        fields=("place_id", "reason"),
    )
    refresh_place_alerts()
