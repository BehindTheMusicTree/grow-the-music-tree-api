from unittest.mock import patch

import pytest
from django.urls import reverse
from rest_framework.test import APIClient
from the_music_tree_genre_graph import GraphValidationError

from grow.genre_graph.models import GenreClassificationParent
from grow.genre_graph.parents import classification_links
from grow.genre_graph.roots import WORLD_ROOT_ID
from grow.genre_graph.service import merge_reference_genres, reference_graph_revision
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.curation.CurationReviewItem import CurationReviewItem
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import install_song_graph

pytestmark = pytest.mark.django_db

_OVERVIEW = {"isOverview": True}
_WORLD = {"isOverview": True, "isUmbrella": True}
_PROVENANCE = {"decisionId": "merge", "source": "test", "rationale": "Synthetic merge."}


def genres(*names, **kwargs):
    factory = ModelFixtureFactory(default_user=None)
    return [factory.create_genre(name, **kwargs) for name in names]


def parent(genre, kind="classification"):
    return {"uuid": genre.pk, "name": genre.name, "type": kind}


def root(genre):
    return {"uuid": genre.pk, "name": genre.name}


def test_global_chain_then_typed_parent_and_the_declared_root():
    top, middle, leaf = genres("Top", "Middle", "Leaf")
    install_song_graph({genre: [] for genre in (top, middle, leaf)}, classifications=[(middle, top), (leaf, middle)])

    links = classification_links()

    assert links.parents == {middle.pk: [parent(top)], leaf.pk: [parent(middle)]}
    assert links.roots == {genre.pk: root(top) for genre in (top, middle, leaf)}


def test_succession_parent_is_typed_and_passes_the_successor_root():
    world, successor, predecessor = genres("World music", "Music of Russia", "Music of the Soviet Union")
    install_song_graph(
        {world: [], successor: [], predecessor: []},
        relations=[(predecessor, successor, "succession")],
        regional={successor: world},
        node_overrides={world: _WORLD, successor: _OVERVIEW, predecessor: _OVERVIEW},
        identities={world: WORLD_ROOT_ID},
    )

    links = classification_links()

    assert links.parents[predecessor.pk] == [parent(successor, "succession")]
    assert links.roots[predecessor.pk] == root(world)


def test_two_regional_paths_to_world_then_one_root():
    world, left, right, leaf = genres("World music", "Left", "Right", "Leaf")
    install_song_graph(
        {genre: [] for genre in (world, left, right, leaf)},
        classifications=[(leaf, right)],
        regional={left: world, right: world, leaf: left},
        node_overrides={world: _WORLD, left: _OVERVIEW, right: _OVERVIEW},
        identities={world: WORLD_ROOT_ID},
    )

    links = classification_links()

    assert [link["name"] for link in links.parents[leaf.pk]] == ["Left", "Right"]
    assert links.roots[leaf.pk] == root(world)


def test_expression_then_neither_parent_nor_root_moves():
    top, other = genres("Top", "Other")
    world, regional_genre = genres("World music", "Regional genre")
    install_song_graph(
        {genre: [] for genre in (top, other, world, regional_genre)},
        relations=[(regional_genre, other, "expression")],
        regional={regional_genre: world},
        node_overrides={world: _WORLD},
        identities={world: WORLD_ROOT_ID},
    )

    links = classification_links()

    assert links.parents[regional_genre.pk] == [parent(world)]
    assert links.roots[regional_genre.pk] == root(world)


def test_genre_reaching_no_declared_root_has_no_root():
    top, unplaced = genres("Top", "Unplaced overview")
    install_song_graph({top: [], unplaced: []}, node_overrides={unplaced: _OVERVIEW})

    assert unplaced.pk not in classification_links().roots


@pytest.mark.parametrize("shared_root", [True, False])
def test_global_genre_with_two_classification_parents_then_refused_and_nothing_published(shared_root):
    top, other, left, right, leaf = genres("Top", "Other", "Left", "Right", "Leaf")
    identities = {top: "LOCAL:top", other: "LOCAL:other", left: "LOCAL:a", right: "LOCAL:b", leaf: "LOCAL:x"}
    right_parent = top if shared_root else other

    with pytest.raises(GraphValidationError) as error:
        install_song_graph(
            {genre: [] for genre in identities},
            classifications=[(left, top), (right, right_parent), (leaf, left), (leaf, right)],
            identities=identities,
        )

    right_root = "LOCAL:top" if shared_root else "LOCAL:other"
    assert str(error.value) == (
        f"Global genre LOCAL:x has 2 classification parents: LOCAL:a (root LOCAL:top), LOCAL:b (root {right_root})"
    )
    assert error.value.paths == (("LOCAL:x", "LOCAL:a"), ("LOCAL:x", "LOCAL:b"))
    assert reference_graph_revision() is None
    assert not GenreClassificationParent.objects.exists()


def test_merge_on_a_stored_graph_with_two_parents_then_refused():
    # A merge cannot add a parent (the kept node keeps its own), so only a graph published before the check can fail it.
    top, left, right, leaf, target, source = genres("Top", "Left", "Right", "Leaf", "Target", "Source")
    with patch("grow.genre_graph.service.check_classification_cardinality"):
        install_song_graph(
            {genre: [] for genre in (top, left, right, leaf, target, source)},
            classifications=[(left, top), (right, top), (leaf, left), (leaf, right), (target, top), (source, top)],
        )
    revision = reference_graph_revision()
    for genre in (source, target):
        genre.refresh_from_db()

    with pytest.raises(GraphValidationError, match="has 2 classification parents"):
        merge_reference_genres(source=source, target=target, provenance=_PROVENANCE)

    assert reference_graph_revision() == revision
    source.refresh_from_db()
    assert source.graph_node.is_active


@pytest.mark.parametrize("with_display_parent", [True, False])
def test_display_parent_then_no_effect_on_classification(with_display_parent):
    factory = ModelFixtureFactory(default_user=None)
    top = factory.create_genre("Top")
    child = factory.create_genre("Child", **({"parent": top} if with_display_parent else {}))
    install_song_graph({top: [], child: []}, classifications=[(child, top)])

    links = classification_links()

    assert links.parents == {child.pk: [parent(top)]}
    assert links.roots == {top.pk: root(top), child.pk: root(top)}


def test_classification_cycle_then_refused():
    left, right = genres("Left", "Right")

    with pytest.raises(GraphValidationError):
        install_song_graph({left: [], right: []}, classifications=[(left, right), (right, left)])

    assert reference_graph_revision() is None


def test_unexpected_root_then_alert_counting_its_unplaced_descendants():
    top, unplaced, below = genres("Top", "Unplaced overview", "Below")
    install_song_graph(
        {top: [], unplaced: [], below: []},
        regional={below: unplaced},
        node_overrides={unplaced: _OVERVIEW},
        identities={unplaced: "LOCAL:unplaced"},
    )

    alert = CurationReviewItem.objects.get(reason=CurationReviewItem.Reason.UNEXPECTED_ROOT)

    assert alert.item_id == "LOCAL:unplaced"
    assert alert.evidence == {"name": "Unplaced overview", "unplacedDescendants": 1}
    assert unplaced.pk not in classification_links().roots
    assert below.pk not in classification_links().roots


def _get(name, *args, **query):
    response = APIClient().get(reverse(name, args=args), query)
    assert response.status_code == 200, response.content
    return response.json()


def test_every_genre_output_then_new_fields_next_to_the_deprecated_ones():
    top, child, displayed = genres("Topgenre", "Childgenre", "Displayedgenre")
    install_song_graph({top: [], child: [], displayed: []}, classifications=[(child, top)])
    # A display parent the graph does not classify the genre under, as an edited genre can have.
    Genre.objects.filter(pk=displayed.pk).update(parent=top)
    Genre.objects.filter(pk=child.pk).update(parent=top, root=top)
    outside = ModelFixtureFactory(default_user=None).create_genre("Outsidegenre")
    expected_parents = [{"uuid": str(top.pk), "name": "Topgenre", "type": "classification"}]
    expected_root = {"uuid": str(top.pk), "name": "Topgenre"}
    legacy = {"uuid": str(top.pk), "name": "Topgenre"}

    rows = {row["uuid"]: row for row in _get("genre-list")["results"]}
    detail = _get("genre-detail", child.pk)
    for item in (rows[str(child.pk)], detail):
        assert item["classificationParents"] == expected_parents
        assert item["classificationRoot"] == expected_root
        assert item["parent"]["uuid"] == legacy["uuid"]
    assert detail["root"]["uuid"] == legacy["uuid"]
    assert rows[str(child.pk)]["primaryParents"] == [legacy]
    for item in (rows[str(outside.pk)], _get("genre-detail", outside.pk)):
        assert item["classificationParents"] == []
        assert item["classificationRoot"] is None

    hit = _get("genre-search", q="Childgenre")[0]
    assert hit["name"] == "Childgenre"
    assert hit["classificationRoot"] == expected_root
    assert hit["root"] == legacy

    tree = _get("genre-tree")
    node = next(node for node in tree["nodes"] if node["uuid"] == str(child.pk))
    assert node["classificationRootId"] == str(top.pk)
    assert node["rootId"] == node["displayParentId"] == str(top.pk)
    types = {(edge["parentId"], edge["childId"]): edge["type"] for edge in tree["edges"]}
    assert types == {(str(top.pk), str(child.pk)): "classification", (str(top.pk), str(displayed.pk)): None}

    playlist_uuid = child.criteria_playlist.uuid
    listed = next(row for row in _get("genre-playlist-list")["results"] if row["uuid"] == str(playlist_uuid))
    in_tree = next(row for row in _get("genre-playlist-tree", tree_name="global") if row["uuid"] == str(playlist_uuid))
    opened = _get("genre-playlist-detail", playlist_uuid)
    for row in (listed, opened):
        assert row["criteria"]["classificationParents"] == expected_parents
        assert row["criteria"]["classificationRoot"] == expected_root
    assert not {"classificationParents", "classificationRoot"} & in_tree["criteria"].keys()
    for row in (listed, in_tree, opened):
        assert row["parent"] is not None and row["root"] is not None
