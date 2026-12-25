import gc
import weakref
from unittest.mock import patch

import pytest
from django.urls import reverse
from rest_framework.test import APIClient
from the_music_tree_genre_kit.genre_graph.storage import current_payload

from tests.integration.criteria.test_reference_graph import import_graph, payload, reference_configuration

__all__ = ["payload", "reference_configuration"]

pytestmark = pytest.mark.django_db(transaction=True)


class TrackedPayload(dict):
    """A dict cannot be weakly referenced; a subclass can."""


def test_graph_request_releases_the_previous_payload(payload):
    import_graph(payload)
    previous = []
    released = []

    def tracked_payload(dataset):
        if previous:
            released.append(previous[-1]() is None)
        result = TrackedPayload(current_payload(dataset))
        previous.append(weakref.ref(result))
        return result

    client = APIClient()
    url = reverse("reference-graph")
    with patch("grow.view.genre_graph.current_payload", tracked_payload):
        gc.collect()
        # Only the request itself may collect the previous response's reference cycles.
        gc.disable()
        try:
            for _ in range(2):
                response = client.get(url)
                assert response.status_code == 200
                del response
        finally:
            gc.enable()

    assert released == [True]
