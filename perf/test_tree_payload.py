import pytest
from django.urls import reverse
from rest_framework import status

from tests.utils.AppApiClient import AppApiClient


@pytest.mark.django_db(transaction=True)
def test_genre_tree_payload_budget():
    response = AppApiClient().get(reverse("genre-tree"))
    assert response.status_code == status.HTTP_200_OK
    nodes = response.json()["nodes"]
    assert sum(node["treeName"] == "global" for node in nodes) >= 1700
    assert len(response.content) / len(nodes) <= 1100
