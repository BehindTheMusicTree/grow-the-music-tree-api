"""Genres are placed by the published graph only: their `parent` and `root` columns are neither written nor read."""

import pytest
from django.db.models import F
from django.urls import reverse
from rest_framework.test import APIClient

from grow.genre_graph.roots import WORLD_ROOT_ID
from grow.genre_graph.service import merge_reference_genres
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.curation.CurationReviewItem import CurationReviewItem
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import install_song_graph

pytestmark = pytest.mark.django_db


def _genre(name, **kwargs):
    return ModelFixtureFactory(default_user=None).create_genre(name, **kwargs)


def _get(name, *args, **query):
    response = APIClient().get(reverse(name, args=args), query)
    assert response.status_code == 200, response.content
    return response.json()


def _assert_unprojected():
    genres = Genre.objects.all()
    assert genres.exists()
    assert not genres.exclude(parent=None).exists()
    assert not genres.exclude(root=F("pk")).exists()


def test_wrong_columns_then_every_read_follows_the_graph():
    top, child = _genre("Topgenre", wikidata_id="Q888101"), _genre("Childgenre", wikidata_id="Q888102")
    wrong = _genre("Wronggenre", wikidata_id="Q888103", is_unaccepted_root=True)
    install_song_graph({top: [], child: [], wrong: []}, classifications=[(child, top)])
    Genre.objects.filter(pk=child.pk).update(parent=wrong, root=wrong)
    Genre.objects.filter(pk=top.pk).update(parent=child, root=wrong)
    expected_root = {"uuid": str(top.pk), "name": "Topgenre"}

    tree = _get("genre-tree")
    roots = {node["uuid"]: node["classificationRootId"] for node in tree["nodes"]}
    assert roots[str(child.pk)] == roots[str(top.pk)] == str(top.pk)
    assert [(edge["parentId"], edge["childId"]) for edge in tree["edges"]] == [(str(top.pk), str(child.pk))]

    detail = _get("genre-detail", child.pk)
    assert [parent["uuid"] for parent in detail["classificationParents"]] == [str(top.pk)]
    assert detail["classificationRoot"] == expected_root
    assert [item["ascendant"]["uuid"] for item in detail["ascendants"]] == [str(top.pk)]
    assert [item["uuid"] for item in _get("genre-detail", top.pk)["children"]] == [str(child.pk)]

    assert _get("genre-search", q="Childgenre")[0]["classificationRoot"] == expected_root
    child.refresh_from_db()
    assert [row["uuid"] for row in Genre.objects.region_lexicon({child.wikidata_id}, {})] == [child.pk]
    assert Genre.objects._classification_children_count(top) == 1
    assert Genre.objects._classification_children_count(wrong) == 0


def test_import_and_merge_then_no_column_is_projected():
    top, child, other = _genre("Top"), _genre("Child"), _genre("Other")
    install_song_graph({top: [], child: [], other: []}, classifications=[(child, top), (other, top)])

    _assert_unprojected()

    source, target = Genre.objects.get(pk=child.pk), Genre.objects.get(pk=other.pk)
    provenance = {"decisionId": "merge", "source": "test", "rationale": "Synthetic merge."}
    merge_reference_genres(source=source, target=target, provenance=provenance, operation="merge")

    _assert_unprojected()


def test_genre_reaching_no_declared_root_then_listed_without_one():
    top, unplaced = _genre("Top"), _genre("Unplaced overview")
    install_song_graph(
        {top: [], unplaced: []},
        node_overrides={unplaced: {"isOverview": True}},
        identities={unplaced: "LOCAL:unplaced"},
    )

    tree = _get("genre-tree")

    node = next(node for node in tree["nodes"] if node["uuid"] == str(unplaced.pk))
    assert node["classificationRootId"] is None
    assert not [edge for edge in tree["edges"] if edge["childId"] == str(unplaced.pk)]
    alerts = set(CurationReviewItem.objects.values_list("reason", "item_id"))
    assert (CurationReviewItem.Reason.UNEXPECTED_ROOT, "LOCAL:unplaced") in alerts
    assert (CurationReviewItem.Reason.MISSING_ROOT, WORLD_ROOT_ID) in alerts
