import pytest
from django.db import connection
from django.db.models import F

from grow.genre_graph.closure import classification_parents, genre_selections, selected_genres_query
from grow.genre_music.selection import SubgenreScope
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.query_expressions import InSubquery
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import install_graph_from_legacy_links


@pytest.fixture
def tree():
    factory = ModelFixtureFactory(default_user=None)
    root = factory.create_genre("Selection root")
    other_root = factory.create_genre("Other root")
    canonical = factory.create_genre("Canonical child", parent=root)
    canonical.additional_primary_parents.add(other_root)
    regional = factory.create_genre("Regional child", tree_name="regional")
    regional.additional_primary_parents.add(root)
    diamond = factory.create_genre("Diamond", tree_name="regional", parent=regional)
    diamond.additional_primary_parents.add(canonical)
    secondary = factory.create_genre("Secondary only")
    secondary.secondary_parents.add(root)
    install_graph_from_legacy_links()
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
    root, other_root, canonical = tree["root"], tree["other_root"], tree["canonical"]
    assert selections.ancestors[canonical.pk] == {canonical.pk, root.pk, other_root.pk}
    assert canonical.pk in selections.selections[other_root.pk][SubgenreScope.GLOBAL]
    assert tree["secondary"].pk not in selections.selections[root.pk][SubgenreScope.ALL]
    assert set(classification_parents(genre_selections())[canonical.pk]) == {root.pk, other_root.pk}


@pytest.mark.django_db
def test_graph_republication_reloads_closures(tree):
    other_root, canonical = tree["other_root"], tree["canonical"]
    before = genre_selections()
    canonical.additional_primary_parents.remove(other_root)
    token = GenreTreeVersion.current_token()
    install_graph_from_legacy_links()

    assert GenreTreeVersion.current_token() != token
    after = genre_selections()
    assert other_root.pk in before.ancestors[canonical.pk]
    assert other_root.pk not in after.ancestors[canonical.pk]
    assert other_root.pk not in classification_parents(after)[canonical.pk]
