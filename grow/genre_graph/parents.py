"""Classification parents of canonical genres, projected from the graph payload when it is published."""

from collections.abc import Iterable
from uuid import UUID

from grow.genre_graph.models import GenreClassificationParent
from grow.model.criteria.Criteria import Criteria


def project_classification_parents(payload: dict) -> None:
    """Replace the parent table by the payload's classification and succession relations between canonical genres.

    Succession parents (a predecessor overview under its successor) are listed so navigation keeps the chain. The
    graph does not treat them as containment, but access and selection still climb them.

    Runs in the publication transaction, once the genres carry their `genre_graph_id`.
    """
    identities = dict(
        Criteria.objects.filter(user__isnull=True, genre_graph_id__isnull=False).values_list("genre_graph_id", "pk")
    )
    pairs = {
        (identities[relation["childId"]], identities[relation["parentId"]])
        for relation in payload["relations"]
        if relation["type"] in {"classification", "succession"}
        and relation["childId"] in identities
        and relation["parentId"] in identities
    }
    GenreClassificationParent.objects.all().delete()
    GenreClassificationParent.objects.bulk_create(
        GenreClassificationParent(child_id=child, parent_id=parent) for child, parent in sorted(pairs, key=str)
    )


def classification_parents(child_ids: Iterable[UUID] | None = None) -> dict[UUID, list[dict]]:
    """The parents of `child_ids` (every genre when None) in the `primary_parents` shape of criteria
    representations, sorted by (name, pk)."""
    queryset = GenreClassificationParent.objects.all()
    if child_ids is not None:
        queryset = queryset.filter(child_id__in=list(child_ids))
    rows = queryset.values_list("child_id", "parent_id", "parent___name")
    result: dict[UUID, list[dict]] = {}
    for child, parent, name in sorted(rows, key=lambda row: (row[2], row[1])):
        result.setdefault(child, []).append({"uuid": parent, "name": name})
    return result
