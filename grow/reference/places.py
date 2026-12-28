"""Rules of the `place` object type, published by the pipeline (`places` domain).

Pure functions returning the contracts' `PlaceProblem`s; `grow.reference.domains` turns them into publication problems.
A stored place carries a `status` (`active` or `retired`) and a `replacedBy`; the contract's rules see neither.
"""

from collections import defaultdict
from collections.abc import Mapping
from collections.abc import Set as AbstractSet

from the_music_tree_grow_contracts import PlaceProblem, place_problems

from grow.genre_graph.models import GenreLocation

ACTIVE = "active"
RETIRED = "retired"
# Stored only: the contract's rules know nothing of the publication status.
STORED_ONLY_FIELDS = ("status", "replacedBy")


def validate(values: Mapping[str, Mapping], validated: Mapping[str, Mapping]) -> list[PlaceProblem]:
    """Every problem of the complete set of stored places, the contract's rules included.

    A value that is the very object of `validated` (the current edition, checked under the same rules) keeps its shape.
    """
    problems = []
    places = {}
    retired = set()
    unchanged = set()
    for place_id, value in values.items():
        status = value.get("status")
        if status not in (ACTIVE, RETIRED):
            problems.append(PlaceProblem("invalid_place", place_id, {"field": "status"}))
            continue
        if status == RETIRED:
            retired.add(place_id)
        if validated.get(place_id) is value:
            unchanged.add(place_id)
        places[place_id] = {key: field for key, field in value.items() if key not in STORED_ONLY_FIELDS}
    return [*problems, *place_problems(places, retired, shape_checked=unchanged)]


def cited_retirements(
    before: Mapping[str, Mapping], after: Mapping[str, Mapping], touched: AbstractSet[str]
) -> list[PlaceProblem]:
    """The places this publication retires while a genre still cites them. Reads only the touched places."""
    retiring = sorted(
        place_id
        for place_id in touched
        if after.get(place_id, {}).get("status") == RETIRED and before.get(place_id, {}).get("status") == ACTIVE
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
