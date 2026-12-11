import pytest
from django.core.cache import cache
from django.urls import reverse
from rest_framework import status

from grow.model.criteria.children.genre.Genre import Genre
from tests.utils.AppApiClient import AppApiClient


@pytest.mark.django_db(transaction=True)
def test_global_tree_payload_budget():
    # A heavy populated summary must never leak back into the landing-page projection.
    Genre.objects.filter(tree_name="global").update(summary="Representative summary. " * 100)
    cache.clear()
    try:
        response = AppApiClient().get(reverse("genre-playlist-tree"), {"tree_name": "global"})
        assert response.status_code == status.HTTP_200_OK
        rows = response.json()
        assert len(rows) >= 1700
        print(
            f"global-tree payload: {len(rows)} nodes, {len(response.content)} bytes, "
            f"{len(response.content) / len(rows):.1f} bytes/node"
        )
        assert len(response.content) / len(rows) <= 1100
        for row in rows:
            if row["criteria"] is not None:
                assert "summary" not in row["criteria"]
    finally:
        cache.clear()


@pytest.mark.django_db(transaction=True)
def test_genre_selection_tree_payload_budget():
    response = AppApiClient().get(reverse("genre-selection-tree"))
    assert response.status_code == status.HTTP_200_OK
    nodes = response.json()["nodes"]
    assert sum(node["treeName"] == "global" for node in nodes) >= 1700
    assert len(response.content) / len(nodes) <= 1100
