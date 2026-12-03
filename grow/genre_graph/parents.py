"""Classification parents of canonical genres, projected from the graph payload when it is published."""

from uuid import UUID

from grow.genre_graph.models import GenreClassificationParent
from grow.model.criteria.Criteria import Criteria


def project_classification_parents(payload: dict) -> None:
    """Replace the parent table by the payload's classification relations between canonical genres.

    Runs in the publication transaction, once the genres carry their `semantic_identity`.
    """
    identities = dict(
        Criteria.objects.filter(user__isnull=True, semantic_identity__isnull=False).values_list(
            "semantic_identity", "pk"
        )
    )
    pairs = {
        (identities[relation["childId"]], identities[relation["parentId"]])
        for relation in payload["relations"]
        if relation["type"] == "classification"
        and relation["childId"] in identities
        and relation["parentId"] in identities
    }
    GenreClassificationParent.objects.all().delete()
    GenreClassificationParent.objects.bulk_create(
        GenreClassificationParent(child_id=child, parent_id=parent) for child, parent in sorted(pairs, key=str)
    )


def classification_parents() -> dict[UUID, list[dict]]:
    """Every genre's parents in the `primary_parents` shape of criteria representations, sorted by (name, pk)."""
    rows = GenreClassificationParent.objects.values_list("child_id", "parent_id", "parent___name")
    result: dict[UUID, list[dict]] = {}
    for child, parent, name in sorted(rows, key=lambda row: (row[2], row[1])):
        result.setdefault(child, []).append({"uuid": parent, "name": name})
    return result
