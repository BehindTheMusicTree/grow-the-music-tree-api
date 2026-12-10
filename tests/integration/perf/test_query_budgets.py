from collections.abc import Callable
from uuid import uuid4

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType
from the_music_tree_genre_kit.playlist.Playlist import Playlist

from grow.genre_graph.closure import clear_closure_cache
from grow.genre_music.summary import _catalogue_projection
from grow.genre_music.summary_inputs import clear_summary_inputs_cache
from grow.model.artist.Artist import Artist
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.play.Play import Play
from grow.model.playlist.children.criteria.CriteriaPlaylist import CriteriaPlaylist
from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from grow.model.playlist.children.criteria.tag.TagPlaylist import TagPlaylist
from grow.model.song.Song import Song
from tests.utils.AppApiClient import AppApiClient
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.query_budget import SNAPSHOT_ISOLATION, QueryCounts
from tests.utils.song_graph import install_graph_from_parents, install_song_graph, move_song_genre

# Genre playlist summaries read the graph, catalogue and membership buckets in one
# statement, with the closures and parents of the selected genres: no graph read of its own, cold or not. This
# is independent of page and song counts; playback keeps its four-query budget. The tree reads the genres, the
# access rows and the projected parent table. The genre list reads the graph parents of the page in one query.
# Tag and tag playlist lists do not query the graph: tags keep their tree parent.
# Artist genre counts read the genre tree version, then the graph only when that version changed (as
# here: each seed bumps it), then the artist's exact counts and memberships.
# Genre closures come from the graph and are cached per tree version token: a request after a graph write
# reloads them (the cold tree); the tree and summaries reuse the token they already read.
# Exact queries per request, whatever the number of rows or tracks: a gain must lower its budget, so the next
# regression cannot spend the slack. Raising one is a reviewed decision, not a fix.
BUDGETS = {
    "genre-playlist-list": 3,
    "tag-playlist-list": 2,
    "playlist-list": 3,
    "genre-list": 3,
    "tag-list": 2,
    "genre-playlist-detail": 3,
    "playlist-detail": 3,
    "tag-playlist-detail": 2,
    "genre-playlist-tracks": 4,
    "playlist-tracks": 4,
    "plays-list": 4,
    "artist-list": 4,
    "artist-detail": 6,
    "artist-genre-counts": 3,
}

factory = ModelFixtureFactory(default_user=None)


@pytest.fixture(autouse=True)
def budget_configuration(db):
    CriteriaType.objects.get_or_create(pk=0, defaults={"label": "genre"})
    CriteriaType.objects.get_or_create(pk=1, defaults={"label": "tag"})
    GenreTreeVersion.objects.get_or_create(pk=1, defaults={"token": uuid4(), "closure_token": uuid4()})
    for type_id in (0, 1):
        if not Playlist.objects.filter(criteria_playlist__criteria=None, criteria_playlist__type_id=type_id).exists():
            CriteriaPlaylist.objects.create(user=None, criteria=None, type_id=type_id)


def _seed_genres(start: int, stop: int) -> None:
    root = GenrePlaylist.objects.get(criteria__name="Root").criteria if start else factory.create_genre("Root")
    for index in range(start, stop):
        genre = factory.create_genre(f"Genre {index}", parent=root)
        factory.create_tag(f"Tag {index}")
        factory.create_song(title=f"Track {index}", genre=genre)
    install_graph_from_parents()


def _seed_tracks(start: int, stop: int) -> None:
    genre = GenrePlaylist.objects.get(criteria__name="Root").criteria if start else factory.create_genre("Root")
    for index in range(start, stop):
        factory.create_song(title=f"Track {index}", genre=genre)
    install_graph_from_parents()


def _seed_plays(start: int, stop: int) -> None:
    _seed_tracks(start, stop)
    root = GenrePlaylist.objects.get(criteria__name="Root").criteria
    root_playlist = Playlist.objects.get(pk=root.criteria_playlist.pk)
    for track in Song.objects.order_by("created_on")[start:stop]:
        Play.objects.create(content=track)
        Play.objects.create(content=root_playlist)


def _seed_artists(start: int, stop: int) -> None:
    band = Artist.objects.filter(_name="Band").first() or factory.create_artist("Band")
    genre = GenrePlaylist.objects.get(criteria__name="Root").criteria if start else factory.create_genre("Root")
    for index in range(start, stop):
        member = factory.create_artist(f"Member {index}")
        factory.create_artist_membership(band, member, roles=["guitar"])
        factory.create_artist_membership(member, band)
        factory.create_artist_link(member, "official", f"https://member{index}.example")
        factory.create_artist_link(band, "official", f"https://band{index}.example")
        album = factory.create_album(f"Album {index}")
        album.album_artists.set([band, member])
        factory.create_song(title=f"Track {index}", genre=genre, artists=[band, member])
    install_graph_from_parents()


def _seed_artist_genre_counts(start: int, stop: int) -> None:
    band = Artist.objects.filter(_name="Band").first() or factory.create_artist("Band")
    root = GenrePlaylist.objects.get(criteria__name="Root").criteria if start else factory.create_genre("Root")
    for index in range(start, stop):
        genre = factory.create_genre(f"Genre {index}", parent=root)
        factory.create_song(title=f"Track {index}", genre=genre, artists=[band])
        factory.create_song(title=f"Unplayable {index}", genre=genre, artists=[band], youtube_video_id=None)
    install_graph_from_parents()


def _root_playlist_path(name: str) -> str:
    return reverse(name, kwargs={"pk": GenrePlaylist.objects.get(criteria__name="Root").uuid})


SNAPSHOT_ENDPOINTS = {
    "genre-playlist-list",
    "tag-playlist-list",
    "playlist-list",
    "genre-list",
    "genre-playlist-detail",
    "playlist-detail",
    "tag-playlist-detail",
    "genre-playlist-tracks",
    "playlist-tracks",
}


LIST_PATH = {"page_size": 100}
SCENARIOS: dict[str, tuple[Callable[[int, int], None], Callable[[], str]]] = {
    "genre-playlist-list": (_seed_genres, lambda: reverse("genre-playlist-list")),
    "tag-playlist-list": (_seed_genres, lambda: reverse("tag-playlist-list")),
    "playlist-list": (_seed_genres, lambda: reverse("playlist-list")),
    "genre-list": (_seed_genres, lambda: reverse("genre-list")),
    "tag-list": (_seed_genres, lambda: reverse("tag-list")),
    "genre-playlist-detail": (_seed_tracks, lambda: _root_playlist_path("genre-playlist-detail")),
    "playlist-detail": (_seed_tracks, lambda: _root_playlist_path("playlist-detail")),
    "tag-playlist-detail": (
        _seed_genres,
        lambda: reverse("tag-playlist-detail", kwargs={"pk": TagPlaylist.objects.get(criteria__name="Tag 0").uuid}),
    ),
    "genre-playlist-tracks": (_seed_tracks, lambda: _root_playlist_path("genre-playlist-tracks")),
    "playlist-tracks": (_seed_tracks, lambda: _root_playlist_path("playlist-tracks")),
    "plays-list": (_seed_plays, lambda: reverse("play-list")),
    "artist-list": (_seed_artists, lambda: reverse("artist-list")),
    "artist-genre-counts": (
        _seed_artist_genre_counts,
        lambda: reverse("artist-genre-counts", kwargs={"pk": Artist.objects.get(_name="Band").uuid}),
    ),
    "artist-detail": (
        _seed_artists,
        lambda: reverse("artist-detail", kwargs={"pk": Artist.objects.get(_name="Band").uuid}),
    ),
}


def _count_queries(path: str, *, warm: bool = False) -> QueryCounts:
    client = AppApiClient()
    if warm:
        client.get(path, LIST_PATH)  # artist counts read the closure cache, keyed by the tree version the seed bumped
    with CaptureQueriesContext(connection) as queries:
        response = client.get(path, LIST_PATH)
    assert response.status_code == status.HTTP_200_OK
    return QueryCounts.from_queries(queries.captured_queries)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("endpoint", BUDGETS)
def test_query_count_is_constant_and_within_budget(endpoint):
    seed, path = SCENARIOS[endpoint]
    seed(0, 2)
    few_rows = _count_queries(path(), warm=endpoint.startswith("artist-")).assert_protocol(
        snapshot=endpoint in SNAPSHOT_ENDPOINTS, vendor=connection.vendor
    )
    seed(2, 12)
    many_rows = _count_queries(path(), warm=endpoint.startswith("artist-")).assert_protocol(
        snapshot=endpoint in SNAPSHOT_ENDPOINTS, vendor=connection.vendor
    )

    assert (few_rows, many_rows) == (many_rows, many_rows), f"{endpoint} issues queries per row"
    assert many_rows == BUDGETS[endpoint], f"{endpoint}: {many_rows} queries, budget {BUDGETS[endpoint]}"


GENRE_DETAIL_BUDGET = 11


# Calibrated when these tests ran on SQLite: the snapshot isolation and the catalogue source gate
# (grow/genre_music/source_gate.py) issue these statements on PostgreSQL only. Any other statement, another advisory
# lock included, still counts.
SQLITE_CALIBRATION_EXCLUDED = frozenset(
    {SNAPSHOT_ISOLATION, "SHOW TRANSACTION_ISOLATION", "SELECT PG_ADVISORY_XACT_LOCK(716731928417)"}
)


def _count_calibrated(queries) -> int:
    return sum(" ".join(q["sql"].upper().split()) not in SQLITE_CALIBRATION_EXCLUDED for q in queries.captured_queries)


@pytest.mark.django_db(transaction=True)
def test_genre_detail_query_count_ignores_graph_cache_and_writes():
    _seed_genres(0, 3)
    install_graph_from_parents()
    genre = Genre.objects.filter(user__isnull=True).first()
    song = factory.create_song(title="Detail song", genre=genre)
    move_song_genre(song, genre)
    other = Genre.objects.filter(user__isnull=True).exclude(pk=genre.pk).first()
    path = reverse("genre-detail", kwargs={"pk": genre.uuid})

    def count() -> int:
        with CaptureQueriesContext(connection) as queries:
            response = AppApiClient().get(path)
        assert response.status_code == status.HTTP_200_OK
        return _count_calibrated(queries)

    count()
    warm = count()
    clear_closure_cache()
    _catalogue_projection.cache_clear()
    clear_summary_inputs_cache()
    cold = count()
    move_song_genre(song, other)
    post_write = count()

    assert (warm, cold, post_write) == (GENRE_DETAIL_BUDGET,) * 3


TREE_BUDGETS = {"cold": 7, "warm": 1, "not-modified": 1}


def _count_tree_queries(**headers) -> int:
    client = AppApiClient()
    with CaptureQueriesContext(connection) as queries:
        response = client.get(reverse("genre-playlist-tree"), {"tree_name": "global"}, **headers)
    assert response.status_code in (status.HTTP_200_OK, status.HTTP_304_NOT_MODIFIED)
    return QueryCounts.from_queries(queries.captured_queries).assert_protocol(snapshot=True, vendor=connection.vendor)


@pytest.mark.django_db(transaction=True)
def test_genre_tree_query_count_is_constant_and_within_budget():
    cache.clear()
    _seed_genres(0, 2)
    few_rows = _count_tree_queries()
    _seed_genres(2, 12)
    many_rows = _count_tree_queries()
    etag = AppApiClient().get(reverse("genre-playlist-tree"), {"tree_name": "global"})["ETag"]
    counts = {
        "cold": many_rows,
        "warm": _count_tree_queries(),
        "not-modified": _count_tree_queries(HTTP_IF_NONE_MATCH=etag),
    }

    assert few_rows == many_rows, "genre-playlist-tree issues queries per row"
    assert counts == TREE_BUDGETS


# Measured on the merged tree: genre playlists take no position shift on prepend (#694).
REPARENT_BUDGET = 22


def _count_reparent_queries(track_count: int) -> int:
    root = factory.create_genre(f"Root {track_count}")
    old_parent = factory.create_genre(f"Old {track_count}", parent=root)
    new_parent = factory.create_genre(f"New {track_count}", parent=root)
    moved = factory.create_genre(f"Moved {track_count}", parent=old_parent)
    for index in range(track_count):
        factory.create_song(title=f"Moved track {track_count}-{index}", genre=moved)
        factory.create_song(title=f"Parent track {track_count}-{index}", genre=new_parent)
    install_graph_from_parents()
    with CaptureQueriesContext(connection) as queries:
        Genre.objects.update_instance(moved, parent=new_parent)
    return _count_calibrated(queries)


@pytest.mark.django_db(transaction=True)
def test_reparent_query_count_is_constant_and_within_budget():
    few_rows = _count_reparent_queries(2)
    many_rows = _count_reparent_queries(12)

    assert few_rows == many_rows, "reparenting issues queries per track"
    assert many_rows == REPARENT_BUDGET, f"reparent: {many_rows} queries"


# Postgres-only (trigram operators); the cache is cleared so the lookup itself is counted.
SEARCH_BUDGETS = {"genre-search": 3, "artist-search": 3}
SEARCH_SEEDS = {"genre-search": _seed_genres, "artist-search": _seed_artists}


def _count_search_queries(route: str) -> int:
    cache.clear()
    client = AppApiClient()
    with CaptureQueriesContext(connection) as queries:
        response = client.get(reverse(route), {"q": "member" if route == "artist-search" else "genre"})
    assert response.status_code == status.HTTP_200_OK
    return QueryCounts.from_queries(queries.captured_queries).assert_protocol(
        snapshot=route == "genre-search", vendor=connection.vendor, transaction=route == "artist-search"
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("route", SEARCH_BUDGETS)
def test_search_query_count_is_constant_and_within_budget(route):
    SEARCH_SEEDS[route](0, 2)
    few_rows = _count_search_queries(route)
    SEARCH_SEEDS[route](2, 12)
    many_rows = _count_search_queries(route)

    assert few_rows == many_rows, f"{route} issues queries per row"
    assert many_rows == SEARCH_BUDGETS[route], f"{route}: {many_rows} queries"


# A songs list page with a genre filter: the query count is the same on the first and the third page,
# whatever the pagination mode (numbered pages today, cursor next). The genre lookup also sizes the selection
# (small ones page through an id array, #728), without a query of its own.
SONG_LIST_BUDGET = 7


@pytest.mark.django_db(transaction=True)
def test_song_list_query_count_is_constant_across_pages_and_within_budget():
    _seed_tracks(0, 12)
    # `.criteria` is the base row: the graph import needs its Genre child.
    genre = GenrePlaylist.objects.get(criteria__name="Root").criteria.genre
    install_song_graph({genre: list(Song.objects.all())})
    client = AppApiClient()
    # The first request creates the admin user and its profile; keep that out of the counted queries.
    client.get(reverse("song-list"), {"genre": str(genre.uuid), "page_size": 1})
    counts = []
    for page in (1, 3):
        params = {"genre": str(genre.uuid), "ordering": "title", "page": page, "page_size": 4}
        with CaptureQueriesContext(connection) as queries:
            response = client.get(reverse("song-list"), params)
        assert response.status_code == status.HTTP_200_OK, response.content[:500]
        assert not [q["sql"] for q in queries.captured_queries if "genregraph" in q["sql"] and '"payload"' in q["sql"]]
        counts.append(
            QueryCounts.from_queries(queries.captured_queries).assert_protocol(snapshot=True, vendor=connection.vendor)
        )

    assert counts[0] == counts[1], f"song-list issues a different number of queries per page: {counts}"
    assert counts[0] == SONG_LIST_BUDGET, f"song-list: {counts[0]} queries, budget {SONG_LIST_BUDGET}"
