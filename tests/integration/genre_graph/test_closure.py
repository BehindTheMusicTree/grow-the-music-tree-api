import pytest
from django.db import connection
from django.db.models import F
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel
from the_music_tree_genre_kit.genre_graph.models import GenreGraphAccess, GraphScope
from the_music_tree_genre_kit.genre_graph.storage import replace_track_attributions

from grow.genre_graph.closure import (
    clear_closure_cache,
    closures_from_access,
    genre_selections,
    selected_closure_cache,
    selected_genres_query,
)
from grow.genre_graph.models import CLASSIFICATION_SCOPE, GenreClosure
from grow.genre_graph.parents import classification_links
from grow.genre_graph.service import DATASET_KEY
from grow.genre_music.selection import SubgenreScope
from grow.genre_music.summary import genre_playlist_summaries
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.Criteria import Criteria
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.playlist.children.criteria.CriteriaPlaylist import CriteriaPlaylist
from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from grow.model.song.Song import Song
from grow.query_expressions import InSubquery
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import (
    install_graph_from_parents,
    install_song_graph,
    link_extra_parents,
    move_song_genre,
    unlink_extra_parent,
)


@pytest.fixture
def tree():
    factory = ModelFixtureFactory(default_user=None)
    root = factory.create_genre("Selection root")
    other_root = factory.create_genre("Other regional parent", tree_name="regional")
    canonical = factory.create_genre("Canonical child", parent=root)
    regional = factory.create_genre("Regional child", tree_name="regional")
    link_extra_parents(regional, root)
    diamond = factory.create_genre("Diamond", tree_name="regional", parent=regional)
    link_extra_parents(diamond, other_root)
    secondary = factory.create_genre("Secondary only")
    install_graph_from_parents()
    kept = factory.create_genre("Kept without node")
    return {
        "root": root,
        "other_root": other_root,
        "canonical": canonical,
        "regional": regional,
        "diamond": diamond,
        "secondary": secondary,
        "kept": kept,
    }


@pytest.mark.django_db
def test_sql_selection_follows_graph_access_scopes(tree, django_assert_num_queries):
    root, canonical, regional, diamond = (tree[key] for key in ("root", "canonical", "regional", "diamond"))
    expected = {
        SubgenreScope.GLOBAL: {root.pk, canonical.pk},
        SubgenreScope.REGIONAL: {root.pk, regional.pk, diamond.pk},
        SubgenreScope.ALL: {root.pk, canonical.pk, regional.pk, diamond.pk},
    }
    for scope, ids in expected.items():
        query = selected_genres_query(root.pk, scope, using=connection.alias)
        with django_assert_num_queries(1):
            result = list(Genre.objects.filter(InSubquery(F("pk"), query)).values_list("pk", flat=True))
        assert set(result) == ids
        assert len(result) == len(ids)


@pytest.mark.django_db
@pytest.mark.parametrize("scope", list(SubgenreScope))
def test_genre_without_graph_node_selects_only_itself(tree, scope):
    kept = tree["kept"]
    query = selected_genres_query(kept.pk, scope, using=connection.alias)
    assert set(Genre.objects.filter(InSubquery(F("pk"), query)).values_list("pk", flat=True)) == {kept.pk}
    assert genre_selections().selections[kept.pk][SubgenreScope.ALL] == {kept.pk}
    assert genre_selections().ancestors[kept.pk] == {kept.pk}


@pytest.mark.django_db
def test_selections_roll_up_to_every_classification_parent(tree):
    selections = genre_selections()
    regional, other_root, diamond = tree["regional"], tree["other_root"], tree["diamond"]
    assert {regional.pk, other_root.pk} <= selections.ancestors[diamond.pk]
    assert diamond.pk in selections.selections[other_root.pk][SubgenreScope.ALL]
    assert tree["secondary"].pk not in selections.selections[tree["root"].pk][SubgenreScope.ALL]
    assert {p["uuid"] for p in classification_links().parents[diamond.pk]} == {regional.pk, other_root.pk}


@pytest.mark.django_db
def test_closures_from_access_match_genre_selections(tree):
    selections = genre_selections()
    by_node = dict(Genre.objects.exclude(graph_node_id=None).values_list("graph_node_id", "pk"))
    access = [
        (by_node[a], scope, by_node[d])
        for a, d, scope in GenreGraphAccess.objects.filter(
            ancestor__is_active=True, descendant__is_active=True
        ).values_list("ancestor_id", "descendant_id", "scope")
        if a in by_node and d in by_node
    ]
    assert closures_from_access(dict(selections.tree_names), access) == selections.selections


@pytest.mark.django_db
def test_projected_closures_match_genre_selections(tree):
    selections = genre_selections()
    rows = list(GenreClosure.objects.values_list("playlist_id", "ancestor_id", "scope", "descendant_id"))
    assert all(selections.playlists[ancestor] == playlist for playlist, ancestor, _, _ in rows)
    projected = closures_from_access(
        dict(selections.tree_names), [(ancestor, scope, descendant) for _, ancestor, scope, descendant in rows]
    )
    assert projected == selections.selections
    assert all(
        scope in {GraphScope.EXTENDED, CLASSIFICATION_SCOPE}
        for _, ancestor, scope, _ in rows
        if selections.tree_names[ancestor] != "global"
    )
    assert tree["kept"].pk not in {ancestor for _, ancestor, _, _ in rows}


@pytest.mark.django_db
def test_graph_republication_reprojects_closures(tree):
    other_root, diamond = tree["other_root"], tree["diamond"]
    ancestors = GenreClosure.objects.filter(descendant_id=diamond.pk, scope=GraphScope.EXTENDED).values_list(
        "ancestor_id", flat=True
    )
    assert other_root.pk in set(ancestors)
    unlink_extra_parent(diamond, other_root)
    token = GenreTreeVersion.current_closure_token()
    install_graph_from_parents()

    assert GenreTreeVersion.current_closure_token() != token
    assert set(ancestors.all()) == genre_selections().ancestors[diamond.pk]


@pytest.mark.django_db
def test_classification_parents_are_projected_sorted_by_name(tree):
    parents = classification_links().parents
    assert [p["name"] for p in parents[tree["diamond"].pk]] == ["Other regional parent", "Regional child"]
    assert tree["root"].pk not in parents


@pytest.mark.django_db
def test_graph_republication_reloads_closures(tree):
    other_root, diamond = tree["other_root"], tree["diamond"]
    before = genre_selections()
    unlink_extra_parent(diamond, other_root)
    token = GenreTreeVersion.current_token()
    install_graph_from_parents()

    assert GenreTreeVersion.current_token() != token
    after = genre_selections()
    assert other_root.pk in before.ancestors[diamond.pk]
    assert other_root.pk not in after.ancestors[diamond.pk]
    assert other_root.pk not in {p["uuid"] for p in classification_links().parents[diamond.pk]}


@pytest.mark.django_db
@pytest.mark.parametrize("scope", list(SubgenreScope))
def test_genre_on_inactive_node_selects_only_itself(tree, scope):
    secondary = Genre.objects.get(pk=tree["secondary"].pk)
    node = secondary.graph_node
    with connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE {connection.ops.quote_name(node._meta.db_table)} SET is_active = FALSE WHERE id = %s", [node.pk]
        )
    query = selected_genres_query(secondary.pk, scope, using=connection.alias)

    assert set(Genre.objects.filter(InSubquery(F("pk"), query)).values_list("pk", flat=True)) == {secondary.pk}
    assert genre_selections().selections[secondary.pk][SubgenreScope.ALL] == {secondary.pk}


@pytest.mark.django_db
def test_track_writes_follow_graph_ancestors_and_replace_stale_memberships():
    factory = ModelFixtureFactory(default_user=None)
    rock, metal, jazz = (factory.create_genre(name) for name in ("Rock", "Metal", "Jazz"))
    fusion = factory.create_genre("Fusion", parent=rock)
    graph = {genre: [] for genre in (rock, metal, jazz, fusion)}
    overviews = {genre: {"isOverview": True} for genre in (rock, metal, jazz)}
    install_song_graph(graph, classifications=[(fusion, rock), (fusion, metal)], node_overrides=overviews)

    def memberships():
        rels = TrackPlaylistRel.objects.filter(track=song)
        return set(rels.values_list("playlist__criteria_playlist__criteria_id", flat=True))

    song = factory.create_song(title="Song", genre=fusion)
    move_song_genre(song, fusion)
    assert memberships() == {rock.pk, metal.pk, fusion.pk}

    # A republication leaves memberships behind until the song is written again.
    install_song_graph(graph, classifications=[(fusion, jazz)], node_overrides=overviews)
    move_song_genre(song, jazz)
    assert memberships() == {jazz.pk}
    move_song_genre(song, fusion)
    assert memberships() == {jazz.pk, fusion.pk}
    song = Song.objects.update_instance(song, youtube_video_id=None)
    assert memberships() == set()


def _rename(genre: Genre, name: str) -> None:
    Criteria.objects.filter(pk=genre.pk).update(_name=name)


@pytest.mark.django_db
def test_closure_token_follows_only_closure_sources(tree):
    root = tree["root"]
    tokens = GenreTreeVersion.current_tokens()
    ModelFixtureFactory(default_user=None).create_song(title="Closure-neutral song", genre=root)
    CriteriaPlaylist.objects.filter(criteria=root).update(views_count=F("views_count") + 1)
    token, closure_token = GenreTreeVersion.current_tokens()
    assert token != tokens[0]
    assert closure_token == tokens[1]

    _rename(root, "Renamed root")
    assert GenreTreeVersion.current_closure_token() != closure_token


@pytest.mark.django_db
def test_closure_caches_survive_song_writes_and_reload_on_rename_and_republication(tree):
    root = tree["root"]
    playlist = GenrePlaylist.objects.get(criteria=root).pk
    clear_closure_cache()
    selections = genre_selections()
    summary = genre_playlist_summaries({playlist})[playlist]
    selected = selected_closure_cache()

    song = ModelFixtureFactory(default_user=None).create_song(title="Cached closure song", genre=tree["canonical"])
    node = Genre.objects.get(pk=tree["canonical"].pk).graph_node
    replace_track_attributions(
        key=DATASET_KEY,
        track_id=song.pk,
        attributions={node.identity: [{"decisionId": "cached", "source": "fixture:test", "rationale": "Test."}]},
        expected_revision=node.dataset.revision,
        expected_assignment_revision=None,
    )
    assert genre_selections() is selections
    after_write = genre_playlist_summaries({playlist})[playlist]
    assert selected_closure_cache() is selected
    catalogue = after_write["catalogue"]["genre_and_subgenres_tracks_count"]["global"]
    assert catalogue == summary["catalogue"]["genre_and_subgenres_tracks_count"]["global"] + 1

    _rename(root, "Renamed root")
    renamed = genre_selections()
    assert renamed is not selections
    genre_playlist_summaries({playlist})
    assert selected_closure_cache()[0] != selected[0]

    selected = selected_closure_cache()
    install_graph_from_parents()
    assert genre_selections() is not renamed
    genre_playlist_summaries({playlist})
    assert selected_closure_cache()[0] != selected[0]


@pytest.mark.django_db
def test_succession_parents_are_projected_and_selected_through():
    factory = ModelFixtureFactory(default_user=None)
    successor = factory.create_genre("Music of Russia")
    predecessor = factory.create_genre("Music of the Soviet Union")
    overview = {"isOverview": True}
    install_song_graph(
        {successor: [], predecessor: []},
        relations=[(predecessor, successor, "succession")],
        node_overrides={successor: overview, predecessor: overview},
    )

    assert classification_links().parents == {
        predecessor.pk: [{"uuid": successor.pk, "name": "Music of Russia", "type": "succession"}]
    }
    assert successor.pk in genre_selections().ancestors[predecessor.pk]
