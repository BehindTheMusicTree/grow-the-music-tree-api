import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from grow.genre_music.views import bulk_genre_views_count, genre_views_count
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.genre_views.GenreViewWeight import GenreViewWeight
from grow.model.song.Song import Song
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import install_graph_from_parents, install_song_graph, link_extra_parents

pytestmark = pytest.mark.django_db


@pytest.fixture
def genres():
    """A regional diamond (a global genre has one parent): `shared` has two parents under `root`, so `root` must count it once."""
    factory = ModelFixtureFactory(default_user=None)
    root = factory.create_genre("Root", tree_name="regional")
    left = factory.create_genre("Left", tree_name="regional", parent=root)
    right = factory.create_genre("Right", tree_name="regional", parent=root)
    shared = factory.create_genre("Shared", tree_name="regional", parent=left)
    link_extra_parents(shared, right)
    unweighted = factory.create_genre("Unweighted leaf", tree_name="regional", parent=right)
    install_graph_from_parents()
    without_node = factory.create_genre("Without node")
    return {
        "root": root,
        "left": left,
        "right": right,
        "shared": shared,
        "unweighted": unweighted,
        "without_node": without_node,
    }


def _views(annotation) -> dict:
    return dict(Genre.objects.annotate(views=annotation).values_list("pk", "views"))


def _weigh(genres, **weights) -> None:
    GenreViewWeight.objects.all().delete()
    GenreViewWeight.objects.bulk_create(
        GenreViewWeight(genre_id=genres[name].pk, views_count=views) for name, views in weights.items()
    )


def test_bulk_views_match_the_correlated_views(genres):
    # Past 2**53, a total that went through a float would be rounded.
    big = 2**53
    _weigh(genres, root=1, left=10, shared=big, without_node=7)

    bulk = _views(bulk_genre_views_count())

    assert {name: bulk[genre.pk] for name, genre in genres.items()} == {
        "root": big + 11,
        "left": big + 10,
        "right": big,
        "shared": big,
        "unweighted": 0,
        "without_node": 7,
    }
    assert bulk == _views(genre_views_count())


def test_bulk_views_are_zero_without_any_weight(genres):
    _weigh(genres)

    assert set(_views(bulk_genre_views_count()).values()) == {0}


def test_genre_tree_sums_views_once_for_all_genres(genres):
    _weigh(genres, left=10, shared=5)

    with CaptureQueriesContext(connection) as queries:
        response = APIClient().get(reverse("genre-tree"))

    assert response.status_code == 200, response.content
    views = {node["uuid"]: node["viewsCount"] for node in response.json()["nodes"]}
    assert (views[str(genres["root"].pk)], views[str(genres["right"].pk)]) == (15, 5)
    (sql,) = [query["sql"] for query in queries if "grow_genre_view_weight" in query["sql"]]
    with connection.cursor() as cursor:
        cursor.execute(f"EXPLAIN {sql}")
        plan = "\n".join(row[0] for row in cursor.fetchall())
    assert "InitPlan" in plan
    assert "SubPlan" not in plan


def test_region_lexicon_rolls_up_views(genres):
    _weigh(genres, left=10, shared=5)
    item_ids = set(
        Genre.objects.filter(pk__in=[genres["root"].pk, genres["right"].pk]).values_list("genre_graph_id", flat=True)
    )

    rows = Genre.objects.region_lexicon(item_ids, {})

    assert {row["uuid"]: row["views_count"] for row in rows} == {genres["root"].pk: 15, genres["right"].pk: 5}


@pytest.fixture
def playable_song():
    factory = ModelFixtureFactory(default_user=None)
    genre = factory.create_genre("Weighted")
    song = factory.create_song("Song", genre, first_release_year=2000)
    install_song_graph({genre: [song]})
    return genre, song


def _weight(genre) -> int | None:
    return GenreViewWeight.objects.filter(genre_id=genre.pk).values_list("views_count", flat=True).first()


def _execute(sql: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(sql)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE grow_song SET first_release_year = 2001 WHERE FALSE",
        "UPDATE grow_song SET first_release_year = 2001",
        "DELETE FROM grow_genre_view_weight WHERE FALSE",
    ],
    ids=["matching-no-song", "year-only", "empty-weight-delete"],
)
def test_write_without_view_change_preserves_tree_token(playable_song, statement):
    tokens = GenreTreeVersion.current_tokens()

    _execute(statement)

    assert GenreTreeVersion.current_tokens() == tokens


def test_song_view_changes_rotate_tree_token(playable_song):
    genre, song = playable_song
    assert _weight(genre) is None

    for views in (10, 17):
        token, closure_token = GenreTreeVersion.current_tokens()

        Song.objects.filter(pk=song.pk).update(youtube_view_count=views)

        assert _weight(genre) == views
        assert GenreTreeVersion.current_token() != token
        assert GenreTreeVersion.current_closure_token() == closure_token


def test_offsetting_view_changes_preserve_tree_token(playable_song):
    genre, song = playable_song
    other = ModelFixtureFactory(default_user=None).create_song("Other", genre, youtube_video_id="abcdefghijk")
    install_song_graph({genre: [song, other]})
    Song.objects.filter(pk__in=[song.pk, other.pk]).update(youtube_view_count=10)
    token = GenreTreeVersion.current_token()

    _execute(f"UPDATE grow_song SET youtube_view_count = CASE WHEN track_id = '{song.pk}' THEN 11 ELSE 9 END")

    assert _weight(genre) == 20
    assert GenreTreeVersion.current_token() == token


@pytest.mark.parametrize("statement", ["DELETE FROM grow_genre_view_weight", "TRUNCATE grow_genre_view_weight"])
def test_removing_weights_rotates_tree_token(genres, statement):
    _weigh(genres, left=10)
    token = GenreTreeVersion.current_token()

    _execute(statement)

    assert GenreTreeVersion.current_token() != token
