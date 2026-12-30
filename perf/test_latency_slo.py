import statistics
import time
from urllib.parse import parse_qs, urlparse
from uuid import UUID

import pytest
from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Count
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status

from grow.artist_song.rebuild import rebuild_artist_song
from grow.curation.placement import Placements
from grow.genre_graph.closure import clear_closure_cache
from grow.genre_graph.models import GenreClassificationParent
from grow.genre_graph.service import song_genre
from grow.genre_graph.song_selection import UUID_MIDPOINT, select_genre_songs
from grow.genre_music.summary import _catalogue_projection
from grow.genre_music.summary_inputs import clear_summary_inputs_cache
from grow.model.artist.Artist import Artist
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.children.tag.Tag import Tag
from grow.model.genre_catalogue.GenreCatalogueCount import GenreCatalogueCount
from grow.model.song.Song import Song
from grow.youtube_regions import attemptable, with_region_status
from perf.conftest import assert_within_slo, largest_genre, mid_size_genre, published_parent
from tests.utils.AppApiClient import AppApiClient
from tests.utils.query_budget import QueryCounts
from tests.utils.song_graph import move_song_genre

WARMUPS = 2
RUNS = 10

# All ceilings below: 3x the slowest side's pooled p50 across five CI self-comparisons on 2026-11-07,
# rounded up to 10 ms (100 ms above 1 s). Postgres 16, pinned Gold fixtures; calibration links in README.
# Median, not p95: over back-to-back runs p95 is the single worst outlier (GC, noisy CI runners), not a tail.
SLO_MS = {
    "genre-list?page_size=100": 140,
    "artist-genre-counts (Canned Heat)": 30,
    # Calibrated the same way on 2026-11-19 (five develop runs, README "Performance").
    "artist-songs?ordering=title (Canned Heat)": 130,
    "artist-songs?ordering=-albumYear (Canned Heat)": 110,
    # Calibrated on develop run 50106888799 (2026-12-17): pooled p50 6.0 ms and 8.4 ms, ceiling 3x rounded up.
    "genre selection counts (largest genre, genre_only)": 20,
    "genre selection counts (largest genre, regional)": 30,
}

VIEWER_TOKEN = "perf-viewer-token"
# The front always sends the trusted viewer headers, so regional policies are evaluated per row, not skipped.
VIEWER_HEADERS = {"HTTP_X_VIEWER_CONTEXT_TOKEN": VIEWER_TOKEN, "HTTP_X_VIEWER_COUNTRY": "FR"}
HEADERS = {
    "songs tracklist (genre, playable, title, first page)": VIEWER_HEADERS,
    "songs tracklist (genre, playable, title, third page)": VIEWER_HEADERS,
    "songs tracklist (genre, playable, -albumYear, from)": VIEWER_HEADERS,
    "songs genre panel (cursor, second page)": VIEWER_HEADERS,
    "songs genre panel (small genre)": VIEWER_HEADERS,
    "songs genre panel (playableFirst, first page)": VIEWER_HEADERS,
    "artist-songs?page=1&playableFirst (Canned Heat)": VIEWER_HEADERS,
    "artist-songs?page=1&ordering=title (26k songs)": VIEWER_HEADERS,
    "artist-songs?page=200&ordering=-albumYear&playableFirst (26k songs)": VIEWER_HEADERS,
    "genre selection playback (largest genre)": VIEWER_HEADERS,
    "genre selection playback (small genre)": VIEWER_HEADERS,
    "genre selection playback totals (largest genre, first page)": VIEWER_HEADERS,
    "genre selection playback totals (largest genre, from anchor)": VIEWER_HEADERS,
    "genre selection playback totals (largest genre, deep anchor)": VIEWER_HEADERS,
    "genre selection totals (largest genre, all songs, first page)": VIEWER_HEADERS,
    "genre selection totals (largest genre, all songs, middle anchor)": VIEWER_HEADERS,
    "genre selection counts (largest genre)": VIEWER_HEADERS,
    "genre selection counts (grouped)": VIEWER_HEADERS,
    "genre selection counts (largest genre, genre_only)": VIEWER_HEADERS,
    "genre selection counts (largest genre, regional)": VIEWER_HEADERS,
    "genre selection counts (grouped, artist most credited)": VIEWER_HEADERS,
    "genre selection counts (grouped, artist small)": VIEWER_HEADERS,
}
SONGS_PAGE_SIZE = 100


def _largest_artist_genre_counts() -> str:
    artist = Artist.objects.get(_name="Canned Heat")
    return reverse("artist-genre-counts", kwargs={"pk": artist.uuid})


def _artist_by_credits(ordering: str) -> Artist:
    # Report-only grouped-count scenarios: the artist's song count bounds the live fallback they are compared with.
    artists = Artist.objects.all().annotate(songs=Count("tracks_of_artist")).filter(songs__gt=0)
    return artists.order_by(ordering, "pk").first()


def _artist_songs(ordering: str) -> tuple[str, dict]:
    artist = Artist.objects.get(_name="Canned Heat")
    return reverse("song-list"), {"artist": str(artist.uuid), "ordering": ordering, "page_size": 100}


def _songs_get(params: dict) -> dict:
    response = AppApiClient().get(reverse("song-list"), params, **VIEWER_HEADERS)
    assert response.status_code == status.HTTP_200_OK, response.content[:500]
    return response.json()


def _largest_genre_uuid() -> str:
    return str(largest_genre().uuid)


def _songs_tracklist(ordering: str, page: int) -> tuple[str, dict]:
    params = {"genre": _largest_genre_uuid(), "playable": "true", "ordering": ordering, "page_size": SONGS_PAGE_SIZE}
    if page == 1:
        return reverse("song-list"), {**params, "with_total": "true"}
    # Later pages are reached by cursor, without recounting; walking there is not timed.
    cursor: dict = {}
    for _ in range(page - 1):
        next_url = _songs_get({**params, **cursor})["next"]
        assert next_url, f"largest genre has fewer than {page} pages of playable songs"
        cursor = _cursor_param(next_url)
    return reverse("song-list"), {**params, **cursor}


def _cursor_param(next_url: str) -> dict:
    return {"cursor": parse_qs(urlparse(next_url).query)["cursor"][0]}


def _playback_selection(**extra) -> tuple[str, dict]:
    params = {
        "genre": _largest_genre_uuid(),
        "subgenres": "extended",
        "playable": "true",
        "with_total": "true",
        "page_size": SONGS_PAGE_SIZE,
    }
    return reverse("song-selection"), {**params, **extra}


def _playback_total_from_anchor() -> tuple[str, dict]:
    path, params = _playback_selection()
    first_page = AppApiClient().get(path, params, **VIEWER_HEADERS).json()["results"]
    assert len(first_page) > 50, "largest genre has fewer than 50 playable songs"
    return path, {**params, "from": first_page[49]["uuid"]}


def _selection_totals_from_middle_anchor() -> tuple[str, dict]:
    path, params = _playback_selection()
    del params["playable"]
    songs = select_genre_songs(Song.objects.all(), genre=UUID(params["genre"]), coverage=None, subgenres="extended")
    anchor = songs.filter(pk__gte=UUID_MIDPOINT).order_by("pk").values_list("pk", flat=True)[0]
    return path, {**params, "from": str(anchor)}


def _selection_totals_first_page() -> tuple[str, dict]:
    path, params = _playback_selection()
    del params["playable"]
    return path, params


def _playback_total_from_deep_anchor() -> tuple[str, dict]:
    path, params = _playback_selection()
    playable = with_region_status(
        select_genre_songs(Song.objects.all(), genre=UUID(params["genre"]), coverage=None, subgenres="extended"), "FR"
    ).filter(attemptable("FR"))
    return path, {**params, "from": str(playable.order_by("-pk").values_list("pk", flat=True)[0])}


def _songs_tracklist_from() -> tuple[str, dict]:
    genre = _largest_genre_uuid()
    base = {"genre": genre, "playable": "true", "ordering": "-albumYear", "page_size": SONGS_PAGE_SIZE}
    anchor_page = _songs_get({**base, "page": 2})["results"]
    assert len(anchor_page) > 50, "largest genre has fewer than 150 playable songs"
    return reverse("song-list"), {**base, "from": anchor_page[49]["uuid"], "with_total": "true"}


def _songs_genre_panel_second_page() -> tuple[str, dict]:
    params = {"genre": _largest_genre_uuid(), "with_total": "false", "page_size": SONGS_PAGE_SIZE}
    next_url = _songs_get(params)["next"]
    assert next_url, "largest genre has a single page of songs"
    return reverse("song-list"), {**params, **_cursor_param(next_url)}


def _songs_genre_panel_small_genre() -> tuple[str, dict]:
    genre = (
        GenreCatalogueCount.objects.filter(tracks_count__gt=0, genre_id__isnull=False)
        .order_by("tracks_count", "genre_id")
        .values_list("genre_id", flat=True)
        .first()
    )
    assert genre, "fixture has no genre with songs"
    params = {"genre": str(genre), "coverage": "genre_and_subgenres", "subgenres": "all"}
    return reverse("song-list"), {**params, "with_total": "false", "page_size": SONGS_PAGE_SIZE}


def _songs_genre_panel_playable_first_first_page() -> tuple[str, dict]:
    params = {
        "genre": _largest_genre_uuid(),
        "playable_first": "true",
        "with_total": "false",
        "page_size": SONGS_PAGE_SIZE,
    }
    return reverse("song-list"), params


def _artist_songs_playable_first() -> tuple[str, dict]:
    artist = Artist.objects.get(_name="Canned Heat")
    return reverse("song-list"), {
        "artist": str(artist.uuid),
        "ordering": "title",
        "page": 1,
        "playable_first": "true",
        "page_size": 100,
    }


LARGE_ARTIST_SONGS = 26_000


def _large_artist() -> Artist:
    """Canned Heat credited on copies of the fixture's songs: no fixture artist has enough to load a numbered page."""
    artist = Artist.objects.get(_name="Canned Heat")
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "CREATE TEMP TABLE perf_copy ON COMMIT DROP AS SELECT s.track_id AS source_id, gen_random_uuid() AS new_id"
            " FROM grow_song s CROSS JOIN generate_series(1, 4) LIMIT %s",
            [LARGE_ARTIST_SONGS],
        )
        if cursor.rowcount != LARGE_ARTIST_SONGS:
            raise RuntimeError(f"the fixture only yields {cursor.rowcount} song copies")
        cursor.execute(
            "INSERT INTO the_music_tree_genre_kit_track"
            " SELECT (jsonb_populate_record(t, jsonb_build_object('uuid', c.new_id))).*"
            " FROM the_music_tree_genre_kit_track t JOIN perf_copy c ON c.source_id = t.uuid"
        )
        cursor.execute(
            "INSERT INTO grow_song SELECT (jsonb_populate_record(s,"
            " jsonb_build_object('track_id', c.new_id, 'musicbrainz_recording_id', NULL))).*"
            " FROM grow_song s JOIN perf_copy c ON c.source_id = s.track_id"
        )
        cursor.execute(
            "INSERT INTO the_music_tree_genre_kit_track_artists (track_id, artist_id) SELECT new_id, %s FROM perf_copy",
            [artist.uuid],
        )
    rebuild_artist_song()
    with connection.cursor() as cursor:
        for table in ("the_music_tree_genre_kit_track", "grow_song", "the_music_tree_genre_kit_track_artists"):
            cursor.execute(f"ANALYZE {table}")
    return artist


def _large_artist_page(ordering: str, page: int, **extra: str) -> tuple[str, dict]:
    params = {"artist": str(_large_artist().uuid), "ordering": ordering, "page": page, "page_size": 50, **extra}
    return reverse("song-list"), params


def _songs_by_rare_artist_name() -> tuple[str, dict]:
    # The fixture has no artist MBIDs, and a single credit need not mean a rare substring.
    params = {"artists_name": "Evanescence", "with_total": "true", "page_size": SONGS_PAGE_SIZE}
    assert len(_songs_get(params)["results"]) == 1, "expected one song matching Evanescence in the perf fixture"
    return reverse("song-list"), params


PATHS = {
    "genre-list?page_size=100": lambda: (reverse("genre-list"), {"page_size": 100}),
    "artist-genre-counts (Canned Heat)": lambda: (_largest_artist_genre_counts(), {}),
    "artist-songs?ordering=title (Canned Heat)": lambda: _artist_songs("title"),
    "artist-songs?ordering=-albumYear (Canned Heat)": lambda: _artist_songs("-albumYear"),
    # No SLO yet: reported as "pending calibration" so the A/B tracks them before the cursor change.
    "songs tracklist (genre, playable, title, first page)": lambda: _songs_tracklist("title", 1),
    "songs tracklist (genre, playable, title, third page)": lambda: _songs_tracklist("title", 3),
    "songs tracklist (genre, playable, -albumYear, from)": _songs_tracklist_from,
    "songs genre panel (cursor, second page)": _songs_genre_panel_second_page,
    "songs genre panel (small genre)": _songs_genre_panel_small_genre,
    # No SLO yet: reported as "pending calibration" until a Perf run on develop measures them.
    "songs genre panel (playableFirst, first page)": _songs_genre_panel_playable_first_first_page,
    "artist-songs?page=1&playableFirst (Canned Heat)": _artist_songs_playable_first,
    "artist-songs?page=1&ordering=title (26k songs)": lambda: _large_artist_page("title", 1),
    "artist-songs?page=200&ordering=-albumYear&playableFirst (26k songs)": lambda: _large_artist_page(
        "-albumYear", 200, playable_first="true"
    ),
    # New reads: report timings alongside the existing song baselines before calibrating an SLO.
    "genre selection playback (largest genre)": lambda: (
        reverse("song-selection"),
        {"genre": _largest_genre_uuid(), "subgenres": "extended", "playable": "true", "page_size": 100},
    ),
    "genre selection playback (small genre)": lambda: (
        reverse("song-selection"),
        {**_songs_genre_panel_small_genre()[1], "playable": "true"},
    ),
    # The playable total comes from the genre count projection (#922): first page, then a `from` anchor.
    # No SLO yet: reported as "pending calibration" until a Perf run on develop measures them.
    "genre selection playback totals (largest genre, first page)": _playback_selection,
    "genre selection playback totals (largest genre, from anchor)": _playback_total_from_anchor,
    # The anchor is the last playable song: the total counts from it on, on the partial index (#956, #993).
    "genre selection playback totals (largest genre, deep anchor)": _playback_total_from_deep_anchor,
    # Totals of all songs (#993): projected, or counted on the indexes from a middle anchor, where an anchored count
    # reads the most. No unplayable scenario: the CI fixture has no unplayable song in FR in the largest genre.
    "genre selection totals (largest genre, all songs, first page)": _selection_totals_first_page,
    "genre selection totals (largest genre, all songs, middle anchor)": _selection_totals_from_middle_anchor,
    "genre selection counts (largest genre)": lambda: (
        reverse("genre-selection-counts"),
        {"genre": _largest_genre_uuid(), "subgenres": "extended"},
    ),
    "genre selection counts (largest genre, genre_only)": lambda: (
        reverse("genre-selection-counts"),
        {"genre": _largest_genre_uuid(), "coverage": "genre_only"},
    ),
    "genre selection counts (largest genre, regional)": lambda: (
        reverse("genre-selection-counts"),
        {"genre": _largest_genre_uuid(), "coverage": "genre_and_subgenres", "subgenres": "regional"},
    ),
    "genre selection counts (grouped)": lambda: (reverse("genre-grouped-selection-counts"), {}),
    "genre selection counts (grouped, artist most credited)": lambda: (
        reverse("genre-grouped-selection-counts"),
        {"artist": str(_artist_by_credits("-songs").uuid)},
    ),
    "genre selection counts (grouped, artist small)": lambda: (
        reverse("genre-grouped-selection-counts"),
        {"artist": str(_artist_by_credits("songs").uuid)},
    ),
    "genre selection tree": lambda: (reverse("genre-tree"), {}),
    # The fixture walks every song in milliseconds; perf/test_artists_name_plan.py and staging guard the scale case.
    "songs artists_name (rare, with total)": _songs_by_rare_artist_name,
    "songs artists_name (broad, first page)": lambda: (
        reverse("song-list"),
        {"artists_name": "the", "with_total": "false", "page_size": SONGS_PAGE_SIZE},
    ),
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scenario", PATHS)
def test_median_latency_within_slo(scenario, perf_record, settings):
    settings.VIEWER_CONTEXT_TOKEN = VIEWER_TOKEN
    path, params = PATHS[scenario]()
    headers = HEADERS.get(scenario, {})
    client = AppApiClient()
    for _ in range(WARMUPS):
        assert client.get(path, params, **headers).status_code == status.HTTP_200_OK

    timings, query_counts = [], []
    for _ in range(RUNS):
        start = time.perf_counter()
        with CaptureQueriesContext(connection) as queries:
            response = client.get(path, params, **headers)
        assert response.status_code == status.HTTP_200_OK, response.content[:500]
        timings.append((time.perf_counter() - start) * 1000)
        counts = QueryCounts.from_queries(queries)
        query_counts.append(
            counts.assert_protocol(snapshot=scenario != "artist-genre-counts (Canned Heat)", vendor=connection.vendor)
        )

    p50 = statistics.median(timings)
    p95 = statistics.quantiles(timings, n=20)[-1]
    print(f"\n{scenario:<38} queries={max(query_counts):>5}  p50={p50:8.1f}ms  p95={p95:8.1f}ms")
    slo_ms = SLO_MS.get(scenario)
    perf_record(scenario, timings, slo_ms=slo_ms, queries=max(query_counts))
    if slo_ms is not None:
        assert_within_slo(p50, slo_ms)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("playable", [None, "true", "false"])
def test_selection_total_matches_the_live_count(settings, playable):
    """The total (#922, #993) equals the live count of the same selection, first page and anchored."""
    settings.VIEWER_CONTEXT_TOKEN = VIEWER_TOKEN
    path, params = _playback_selection()
    del params["playable"]
    live = select_genre_songs(Song.objects.all(), genre=UUID(params["genre"]), coverage=None, subgenres="extended")
    if playable is not None:
        params["playable"] = playable
        predicate = attemptable("FR")
        live = with_region_status(live, "FR").filter(predicate if playable == "true" else ~predicate)
    client = AppApiClient()
    first = client.get(path, params, **VIEWER_HEADERS)
    assert first.status_code == status.HTTP_200_OK, first.content[:500]
    total = live.count()
    assert first.json()["overallTotal"] == total
    results = first.json()["results"]
    if not results:
        pytest.skip("no song to anchor on in this fixture")
    offset = len(results) // 2
    anchored = client.get(path, {**params, "from": results[offset]["uuid"]}, **VIEWER_HEADERS)
    assert anchored.json()["overallTotal"] == total - offset


# Reparenting a ~250-track genre under the biggest genre timed out (gunicorn 30s) before the set-based track moves.
REPARENT_SLO_MS = 1800


@pytest.mark.django_db(transaction=True)
def test_genre_reparent_median_latency_within_slo(perf_record):
    client = AppApiClient()
    target = largest_genre()
    moved = mid_size_genre(exclude=target)
    original_parent = published_parent(moved)
    url = reverse("genre-detail", kwargs={"pk": moved.uuid})

    timings = []
    for _ in range(3):
        for parent in (target, original_parent):
            start = time.perf_counter()
            response = client.put(url, {"parent": str(parent.uuid)})
            timings.append((time.perf_counter() - start) * 1000)
            assert response.status_code == status.HTTP_200_OK, response.content[:500]
    placement = Placements().get([moved.wikidata_id])[moved.wikidata_id]
    assert placement.parents == {original_parent.wikidata_id}

    p50 = statistics.median(timings)
    print(f"\ngenre reparent ({moved.name})".ljust(39) + f"p50={p50:8.1f}ms  max={max(timings):8.1f}ms")
    perf_record("genre reparent", timings, slo_ms=REPARENT_SLO_MS)
    assert_within_slo(p50, REPARENT_SLO_MS)


@pytest.mark.django_db(transaction=True)
def test_song_genre_write_median_latency_recorded(perf_record):
    # Write-path timing for #827: no SLO yet. It becomes a paired baseline in the A/B, so a write-cost change shows up.
    # Deterministic pick (seeds regenerate pks): the first song by MBID that already has a genre.
    song = (
        Song.objects.filter(musicbrainz_recording_id__isnull=False, membership_genre__isnull=False)
        .order_by("musicbrainz_recording_id")
        .first()
    )
    assert song is not None, "the write scenario needs a song with a genre"
    original = song_genre(song)
    other = Genre.objects.get(pk=mid_size_genre(exclude=original).pk)

    timings = []
    try:
        for _ in range(RUNS):
            for genre in (other, original):
                start = time.perf_counter()
                move_song_genre(song, genre)
                timings.append((time.perf_counter() - start) * 1000)
                assert song_genre(song) == genre
    finally:
        if song_genre(song) != original:
            move_song_genre(song, original)

    p50 = statistics.median(timings)
    print(f"\nsong genre write ({song.title})".ljust(39) + f"p50={p50:8.1f}ms  max={max(timings):8.1f}ms")
    perf_record("song genre write", timings, slo_ms=None)


# Cache cleared before each run: a cached query costs nothing, the SLO is on the projection lookup itself. Short and
# common prefixes match the most rows, the worst case for the over-fetched token tier.
SONG_SEARCH_SLO_MS = {
    "lo": 30,
    "love": 30,
    "the beat": 30,
    "nirvana smells": 20,
    "shado": 30,
    "zzyzxq": 30,
    "billy jean": 30,
    "trip hop": 30,
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("query", SONG_SEARCH_SLO_MS)
def test_song_search_median_latency_within_slo(query, perf_record):
    client = AppApiClient()
    path, params = reverse("song-search"), {"q": query}

    timings = []
    for _ in range(WARMUPS + RUNS):
        cache.clear()
        start = time.perf_counter()
        response = client.get(path, params)
        timings.append((time.perf_counter() - start) * 1000)
        assert response.status_code == status.HTTP_200_OK, response.content[:500]

    p50 = statistics.median(timings[WARMUPS:])
    print(f"\nsong-search?q={query}".ljust(39) + f"results={len(response.data):>3}  p50={p50:8.1f}ms")
    perf_record(f"song-search?q={query}", timings[WARMUPS:], slo_ms=SONG_SEARCH_SLO_MS[query])
    assert_within_slo(p50, SONG_SEARCH_SLO_MS[query])


# Same method as the song search: cache cleared before each run, so the SLO is on the lookup itself. Covers a
# 2-character prefix, a word, an accent-folded form (Alté), a typo and a regional overview, across the ~6k criteria.
SEARCH_SLO_MS = {
    ("genre-search", "ro"): 40,
    ("genre-search", "jazz"): 40,
    ("genre-search", "alte"): 40,
    ("genre-search", "psychadelic rock"): 30,
    ("genre-search", "music of the andes"): 50,
    ("artist-search", "ni"): 20,
    ("artist-search", "nirvana"): 20,
    ("artist-search", "nirvanna"): 20,
    # Provisional until measured in CI: a common word filled from the top popularity bucket, and a query that only
    # similarity answers.
    ("artist-search", "the"): 40,
    ("artist-search", "billy jean"): 40,
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("route", "query"), SEARCH_SLO_MS)
def test_search_median_latency_within_slo(route, query, perf_record):
    client = AppApiClient()
    path, params = reverse(route), {"q": query}

    timings = []
    for _ in range(WARMUPS + RUNS):
        cache.clear()
        start = time.perf_counter()
        response = client.get(path, params)
        timings.append((time.perf_counter() - start) * 1000)
        assert response.status_code == status.HTTP_200_OK, response.content[:500]

    p50 = statistics.median(timings[WARMUPS:])
    print(f"\n{route}?q={query}".ljust(39) + f"results={len(response.data):>3}  p50={p50:8.1f}ms")
    perf_record(f"{route}?q={query}", timings[WARMUPS:], slo_ms=SEARCH_SLO_MS[(route, query)])
    assert_within_slo(p50, SEARCH_SLO_MS[(route, query)])


# The "genre selection tree" scenario measures cache hits: the miss and the 304 are recorded beside it, no SLO yet.
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scenario", ["uncached", "not modified"])
def test_genre_tree_median_latency_recorded(scenario, perf_record):
    client = AppApiClient()
    path = reverse("genre-tree")
    headers = {}
    if scenario == "not modified":
        headers = {"HTTP_IF_NONE_MATCH": client.get(path)["ETag"]}
    expected = status.HTTP_304_NOT_MODIFIED if headers else status.HTTP_200_OK

    timings = []
    for _ in range(WARMUPS + RUNS):
        if scenario == "uncached":
            cache.clear()
        start = time.perf_counter()
        response = client.get(path, **headers)
        timings.append((time.perf_counter() - start) * 1000)
        assert response.status_code == expected, response.content[:500]

    p50 = statistics.median(timings[WARMUPS:])
    print(f"\ngenre selection tree ({scenario})".ljust(39) + f"p50={p50:8.1f}ms")
    perf_record(f"genre selection tree ({scenario})", timings[WARMUPS:], slo_ms=None)


# Five stable CI self-comparisons; 3x the slowest pooled side median, rounded up.
REGION_SLO_MS = {
    "region-map-genres (identity, cold)": 280,
    "region-map-genres (identity, not-modified)": 40,
    "region-map-genres (identity, warm)": 40,
    "region-map-index (gzip, cold)": 10,
    "region-map-index (gzip, not-modified)": 10,
    "region-map-index (gzip, warm)": 10,
    "region-map-index (identity, cold)": 20,
    "region-map-index (identity, not-modified)": 10,
    "region-map-index (identity, warm)": 20,
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("route", "encoding"),
    [
        ("region-map-index", "identity"),
        ("region-map-index", "gzip"),
        ("region-map-genres", "identity"),
    ],
)
@pytest.mark.parametrize("mode", ["cold", "warm", "not-modified"])
def test_region_map_median_latency_within_slo(route, encoding, mode, perf_record):
    client = AppApiClient()
    path = reverse(route)
    headers = {"HTTP_ACCEPT_ENCODING": encoding}
    initial = client.get(path, **headers)
    assert initial.status_code == status.HTTP_200_OK
    if route == "region-map-genres":
        # Number of distinct referenced item IDs present in the pinned Gold graph.
        assert len(initial.json()) == 4653
    if mode == "not-modified":
        headers["HTTP_IF_NONE_MATCH"] = initial["ETag"]
    expected_status = status.HTTP_304_NOT_MODIFIED if mode == "not-modified" else status.HTTP_200_OK
    timings = []
    query_counts = []
    try:
        for run in range(WARMUPS + RUNS):
            if mode == "cold":
                cache.clear()
            start = time.perf_counter()
            with CaptureQueriesContext(connection) as queries:
                response = client.get(path, **headers)
            elapsed = (time.perf_counter() - start) * 1000
            assert response.status_code == expected_status
            if route == "region-map-index" and expected_status == status.HTTP_200_OK:
                assert response.get("Content-Encoding", "identity") == encoding
            if run >= WARMUPS:
                timings.append(elapsed)
                query_counts.append(
                    QueryCounts.from_queries(queries).assert_protocol(snapshot=False, vendor=connection.vendor)
                )
    finally:
        cache.clear()
    scenario = f"{route} ({encoding}, {mode})"
    print(f"\n{scenario}: p50={statistics.median(timings):.1f}ms queries={max(query_counts)}")
    perf_record(scenario, timings, slo_ms=REGION_SLO_MS[scenario], queries=max(query_counts))
    assert_within_slo(statistics.median(timings), REGION_SLO_MS[scenario])


DETAIL_GENRE_IDS = {"Latin": "Q727781", "World": "Q205049", "Rock": "Q11399"}


# Detail ceilings require stable CI self-comparisons; these scenarios still
# participate in the same-runner relative regression gate.
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("name", ["Latin", "World", "Rock", "leaf", "empty", "regional", "tag"])
@pytest.mark.parametrize("mode", ["repeated", "alternating", "cold", "post-write"])
def test_criteria_detail_latency(name, mode, perf_record):
    if name == "tag":
        criteria = Tag.objects.all().order_by("_name").first()
        if criteria is None:
            criteria = Tag.objects.create(name="Detail benchmark")
        route = "tag-detail"
    else:
        genres = Genre.objects.all()
        if name == "leaf":
            criteria = (
                genres.filter(pk__in=GenreCatalogueCount.objects.filter(tracks_count__gt=0).values("genre_id"))
                .exclude(pk__in=GenreClassificationParent.objects.values("parent_id"))
                .order_by("_name", "tree_name")[0]
            )
        elif name == "empty":
            criteria = genres.exclude(
                pk__in=GenreCatalogueCount.objects.filter(tracks_count__gt=0, genre_id__isnull=False).values("genre_id")
            ).order_by("_name", "tree_name")[0]
        elif name == "regional":
            criteria = genres.filter(tree_name="regional").order_by("_name")[0]
        else:
            criteria = genres.get(genre_graph_id=DETAIL_GENRE_IDS[name])
        route = "genre-detail"
    path = reverse(route, kwargs={"pk": criteria.pk})
    alternate_genre = Genre.objects.get(genre_graph_id=DETAIL_GENRE_IDS["World" if name == "Rock" else "Rock"])
    alternate = reverse("genre-detail", kwargs={"pk": alternate_genre.pk})
    written_song = (
        Song.objects.filter(musicbrainz_recording_id__isnull=False).order_by("musicbrainz_recording_id")[0]
        if mode == "post-write"
        else None
    )
    client = AppApiClient()
    timings, queries_per_run = [], []
    for run in range(WARMUPS + RUNS):
        if mode == "cold":
            cache.clear()
            clear_closure_cache()
            _catalogue_projection.cache_clear()
            clear_summary_inputs_cache()
        elif mode == "alternating":
            assert client.get(alternate).status_code == status.HTTP_200_OK
        elif written_song is not None:
            current = song_genre(written_song)
            target = alternate_genre if current is None or current.pk != alternate_genre.pk else None
            move_song_genre(written_song, target)
        start = time.perf_counter()
        with CaptureQueriesContext(connection) as queries:
            response = client.get(path)
        elapsed = (time.perf_counter() - start) * 1000
        assert response.status_code == status.HTTP_200_OK, response.content[:500]
        if run >= WARMUPS:
            timings.append(elapsed)
            queries_per_run.append(
                QueryCounts.from_queries(queries).assert_protocol(snapshot=name != "tag", vendor=connection.vendor)
            )
    scenario = f"criteria-detail {name} ({mode})"
    print(
        f"\n{scenario}: p50={statistics.median(timings):.1f}ms queries={max(queries_per_run)} bytes={len(response.content)}"
    )
    perf_record(scenario, timings, slo_ms=None, queries=max(queries_per_run))
