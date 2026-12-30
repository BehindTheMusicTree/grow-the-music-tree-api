import re
import threading
import time
from uuid import UUID

import psycopg
import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient
from the_music_tree_genre_kit.criteria.CriteriaSide import CriteriaSide
from the_music_tree_genre_kit.criteria.selection.coverage import CriteriaCoverage, parse_coverage
from the_music_tree_genre_kit.genre_graph.models import GenreGraphAttribution, GenreGraphNode, GraphScope
from the_music_tree_genre_kit.genre_graph.storage import effective_attributions, selected_attributions

from grow.genre_graph import selection
from grow.genre_graph.models import GenreClassificationParent
from grow.genre_graph.selection import _parts_size, _selection_parts, _selection_size
from grow.genre_graph.service import DATASET_KEY, reference_dataset, write_song_attributions
from grow.genre_selection_counts.projection import rebuild as rebuild_genre_selection_counts
from grow.genre_selection_counts.reader import GenreSelectionCountsUnavailable
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.genre_catalogue.GenreCatalogueCount import GenreCatalogueCount
from grow.model.song.Song import Song
from grow.model.song_order.SongOrder import SongOrder
from grow.serializer.schema.genre_selection import SelectionSongSerializer
from grow.song_order.rebuild import rebuild_song_order
from grow.view.throttle.SongsListThrottle import SongsListThrottle
from grow.youtube_regions import attemptable, with_region_status
from tests.integration.criteria.test_reference_graph import (
    assignment_revision,
    import_graph,
    payload,
    reference_configuration,
)
from tests.utils.ModelFixtureFactory import ModelFixtureFactory

pytestmark = [pytest.mark.django_db(transaction=True)]

PROVENANCE = {"decisionId": "test", "source": "fixture", "rationale": "Explicit test assignment"}
ASSIGNMENTS = {"dub": "LOCAL:dub", "french dub": "LOCAL:french-dub", "french reggae": "LOCAL:french-reggae"}


@pytest.fixture
def songs(payload):
    factory = ModelFixtureFactory(None)
    created = {name: factory.create_song(name, None) for name in (*ASSIGNMENTS, "unassigned")}
    dataset = import_graph(payload)
    for name, identity in ASSIGNMENTS.items():
        dataset = write_song_attributions(
            song_id=created[name].pk,
            attributions={identity: [PROVENANCE]},
            expected_revision=dataset.revision,
            expected_membership_revision=dataset.membership_revision,
            expected_assignment_revision=assignment_revision(created[name].pk),
        )
    return created


def _song_list(genre, **params):
    query = {"genre": str(genre.pk), "with_total": "false", **params}
    with CaptureQueriesContext(connection) as queries:
        response = APIClient().get(reverse("song-list"), query)
    assert response.status_code == 200, response.content
    return {row["title"] for row in response.json()["results"]}, [q["sql"] for q in queries]


def test_genre_selection_catalogue_and_playback(songs):
    genre = _genre("LOCAL:dub")
    songs["french dub"].youtube_video_id = None
    songs["french dub"].save(update_fields=["youtube_video_id"])
    client = APIClient()
    params = {"genre": genre.pk, "subgenres": "extended"}
    catalogue = client.get(reverse("song-selection"), params)
    playable = client.get(reverse("song-selection"), {**params, "playable": "true"})
    rebuild_genre_selection_counts()
    counts = client.get(reverse("genre-selection-counts"), params)

    assert catalogue.status_code == playable.status_code == counts.status_code == 200
    assert {row["title"] for row in catalogue.json()["results"]} == {"dub", "french dub"}
    assert [row["title"] for row in playable.json()["results"]] == ["dub"]
    assert "playlists" not in playable.json()["results"][0]
    assert counts.json() == {"genreId": str(genre.pk), "catalogueCount": 2, "playableCount": 1}
    unplayable = client.get(reverse("song-selection"), {**params, "playable": "false"})
    assert [row["title"] for row in unplayable.json()["results"]] == ["french dub"]
    for value in ("1", "0", "yes"):
        assert client.get(reverse("song-selection"), {**params, "playable": value}).status_code == 400


def test_selection_playback_plan_follows_membership_revision(songs, monkeypatch):
    monkeypatch.setattr(selection, "SMALL_SELECTION_MAX_SONGS", len(ASSIGNMENTS))
    monkeypatch.setattr(selection, "SPARSE_PLAYABLE_MAX_SONGS", -1)
    genre = _genre("LOCAL:reggae")
    params = {"genre": genre.pk, "subgenres": "extended", "playable": "true"}
    client = APIClient()

    def read_selection():
        with CaptureQueriesContext(connection) as queries:
            result = client.get(reverse("song-selection"), params)
        assert result.status_code == 200
        statements = [q["sql"] for q in queries]
        assert not any("playlist" in sql.lower() for sql in statements)
        return {row["title"] for row in result.json()["results"]}, _page_sql(statements)

    titles, sql = read_selection()
    assert titles == set(ASSIGNMENTS)
    assert _path(sql) == "array"

    before = reference_dataset()
    song_id = songs["unassigned"].pk
    after = write_song_attributions(
        song_id=song_id,
        attributions={"LOCAL:dub": [PROVENANCE]},
        expected_revision=before.revision,
        expected_membership_revision=before.membership_revision,
        expected_assignment_revision=assignment_revision(song_id),
    )
    assert after.revision == before.revision
    assert after.membership_revision != before.membership_revision
    titles, sql = read_selection()
    assert titles == set(songs)
    assert _path(sql) == "probe"


def test_genre_tree_and_grouped_counts(songs):
    rebuild_genre_selection_counts()
    client = APIClient()
    with CaptureQueriesContext(connection) as tree_queries:
        tree = client.get(reverse("genre-tree"))
    with CaptureQueriesContext(connection) as count_queries:
        counts = client.get(reverse("genre-grouped-selection-counts"))
    assert len(tree_queries) <= 8
    assert len(count_queries) <= 9
    closure_sql = [q["sql"].lower() for q in tree_queries if "grow_genre_classification_root" in q["sql"].lower()]
    assert len(closure_sql) == 1
    assert "grow_genre_closure" in closure_sql[0]
    assert not any("playlist" in q["sql"].lower() for q in tree_queries)
    assert not any("playlist" in q["sql"].lower() for q in count_queries)
    assert tree.status_code == counts.status_code == 200
    dub, french_dub = [str(_genre(identity).pk) for identity in ("LOCAL:dub", "LOCAL:french-dub")]
    assert {node["uuid"] for node in tree.json()["nodes"]} >= {dub, french_dub}
    # v9: french dub is an expression of dub, not a tree edge; its tree edge is its display parent, france.
    edges = {(edge["parentId"], edge["childId"]): edge["type"] for edge in tree.json()["edges"]}
    assert (dub, french_dub) not in edges
    assert edges[(str(_genre("LOCAL:france").pk), french_dub)] == "classification"
    for result in counts.json()["results"]:
        genre = result["genreId"] or "genreless"
        assert client.get(reverse("genre-selection-counts"), {"genre": genre}).json() == result
    genreless = client.get(reverse("song-selection"), {"genre": "genreless"})
    assert [row["title"] for row in genreless.json()["results"]] == ["unassigned"]
    assert genreless.json()["results"][0]["genre"] is None


def _tree_nodes(client=None):
    response = (client or APIClient()).get(reverse("genre-tree"))
    assert response.status_code == 200, response.content
    return response.json(), {node["uuid"]: node for node in response.json()["nodes"]}


def test_genre_tree_carries_the_genre_fields_by_uuid(songs):
    dub, reggae, french_dub, french_reggae = (
        _genre(identity) for identity in ("LOCAL:dub", "LOCAL:reggae", "LOCAL:french-dub", "LOCAL:french-reggae")
    )
    Genre.objects.filter(pk=dub.pk).update(side=CriteriaSide.POP)
    Genre.objects.filter(pk=reggae.pk).update(is_umbrella=True)
    Genre.objects.filter(pk=french_dub.pk).update(wikidata_id=None)
    for name, views in (("dub", 1000), ("french dub", 250), ("french reggae", 40)):
        Song.objects.filter(pk=songs[name].pk).update(youtube_view_count=views)

    _, nodes = _tree_nodes()

    assert nodes[str(dub.pk)]["side"] == "pop"
    assert nodes[str(reggae.pk)]["side"] is None
    assert nodes[str(dub.pk)]["isUmbrella"] is False
    assert nodes[str(reggae.pk)]["isUmbrella"] is True
    assert nodes[str(dub.pk)]["wikidataId"] == dub.wikidata_id
    assert nodes[str(french_dub.pk)]["wikidataId"] is None
    assert nodes[str(french_reggae.pk)]["viewsCount"] == 40
    assert nodes[str(french_dub.pk)]["viewsCount"] == 250
    assert nodes[str(dub.pk)]["viewsCount"] == 1250
    assert nodes[str(reggae.pk)]["viewsCount"] == 1290


def test_genre_views_follow_view_and_playability_changes(songs):
    dub, reggae = _genre("LOCAL:dub"), _genre("LOCAL:reggae")
    song = Song.objects.filter(pk=songs["french dub"].pk)

    def views():
        _, nodes = _tree_nodes()
        return nodes[str(dub.pk)]["viewsCount"], nodes[str(reggae.pk)]["viewsCount"]

    song.update(youtube_view_count=None)
    assert views() == (0, 0)
    song.update(youtube_view_count=40)
    assert views() == (40, 40)
    song.update(youtube_view_count=55)
    assert views() == (55, 55)
    song.update(youtube_unplayable_reason="private")
    assert views() == (0, 0)
    song.update(youtube_unplayable_reason=None)
    assert views() == (55, 55)
    song.update(youtube_video_id=None)
    assert views() == (0, 0)


def test_genre_views_move_with_a_reparented_genre(songs, payload):
    dub, roots, reggae = [_genre(f"LOCAL:{name}") for name in ("dub", "roots", "reggae")]
    Song.objects.filter(pk=songs["french dub"].pk).update(youtube_view_count=250)

    def views():
        _, nodes = _tree_nodes()
        return tuple(nodes[str(genre.pk)]["viewsCount"] for genre in (dub, roots, reggae))

    assert views() == (250, 0, 250)
    relation = next(
        row for row in payload["relations"] if (row["childId"], row["parentId"]) == ("LOCAL:french-dub", "LOCAL:dub")
    )
    relation["parentId"] = "LOCAL:roots"
    import_graph(payload, revision=reference_dataset().revision)

    assert views() == (0, 250, 250)


def test_genre_tree_keeps_one_node_per_genre_and_every_parent_edge(songs):
    body, nodes = _tree_nodes()
    ids = {UUID(uuid) for uuid in nodes}
    assert len(ids) == len(body["nodes"])
    assert all({"displayParentId", "rootId"}.isdisjoint(node) for node in nodes.values())
    classification = GenreClassificationParent.objects.filter(parent_id__in=ids, child_id__in=ids)
    expected = {(str(parent), str(child)) for parent, child in classification.values_list("parent_id", "child_id")}
    assert {(edge["parentId"], edge["childId"]) for edge in body["edges"]} == expected
    french_dub = _genre("LOCAL:french-dub")
    incoming = {(edge["parentId"], edge["childId"]) for edge in body["edges"] if edge["childId"] == str(french_dub.pk)}
    assert incoming == {(str(_genre("LOCAL:france").pk), str(french_dub.pk))}


def test_selection_uses_all_published_paths_without_duplicate_songs(songs, payload):
    client = APIClient()
    france = _genre("LOCAL:france")
    dub = _genre("LOCAL:french-dub")
    direct = next(
        r for r in payload["relations"] if r["childId"] == "LOCAL:french-dub" and r["parentId"] == "LOCAL:france"
    )
    bridge = "LOCAL:regional-bridge"
    payload["nodes"].append({"id": bridge, "name": "Regional bridge", "isOverview": False})
    through_bridge = {**direct, "parentId": bridge}
    # An overview parent would give french dub its own region, which replaces the one inherited through the bridge.
    outside_france = {**direct, "parentId": "LOCAL:jamaican-roots"}
    mapping = {genre.graph_node.identity: str(genre.pk) for genre in Genre.objects.select_related("graph_node")}
    mapping[bridge] = None
    dataset = reference_dataset()
    payload["relations"] += [{**direct, "childId": bridge}, through_bridge, outside_france]
    artist = ModelFixtureFactory(None).create_artist("Dub fixture artist")
    songs["french dub"].artists.add(artist)
    scope = {"genre": france.pk, "subgenres": "extended", "artist": artist.pk}
    params = {**scope, "playable": "true", "page_size": 1}

    for removed, added, expected in ((None, None, 1), (direct, None, 1), (through_bridge, None, 0), (None, direct, 1)):
        if removed is not None:
            payload["relations"].remove(removed)
        if added is not None:
            payload["relations"].append(added)
        dataset = import_graph(payload, mapping, dataset.revision)
        page = client.get(reverse("song-selection"), params)
        counts = client.get(reverse("genre-selection-counts"), scope)
        tree = client.get(reverse("genre-tree"))
        assert page.status_code == counts.status_code == tree.status_code == 200
        assert [row["uuid"] for row in page.json()["results"]] == [str(songs["french dub"].pk)] * expected
        assert page.json()["next"] is None
        assert counts.json() == {"genreId": str(france.pk), "catalogueCount": expected, "playableCount": expected}
        assert tree.json()["revision"] == str(dataset.revision)
        edge = {"parentId": str(france.pk), "childId": str(dub.pk), "type": "classification"}
        assert (edge in tree.json()["edges"]) == (removed is None)


def test_selection_pages_and_counts_respect_viewer_country(songs, settings):
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    song = songs["french dub"]
    song.youtube_region_restriction = {"mode": "allowed", "countries": ["FR"]}
    song.save(update_fields=["youtube_region_restriction"])
    genre = _genre("LOCAL:dub")
    params = {"genre": genre.pk, "subgenres": "extended"}
    client = APIClient()
    headers = {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted", "HTTP_X_VIEWER_COUNTRY": "FR"}
    rebuild_genre_selection_counts()
    with CaptureQueriesContext(connection) as queries:
        result = client.get(
            reverse("song-selection"), {**params, "playable": "true", "page_size": 1, "ordering": "title"}, **headers
        )
        page = result.json()
        assert page["overallTotal"] is None
        assert [row["title"] for row in page["results"]] == ["dub"]
        second = client.get(page["next"], **headers).json()
        assert [row["title"] for row in second["results"]] == ["french dub"]
        assert second["next"] is None
        counts = client.get(reverse("genre-selection-counts"), params, **headers)
        assert counts.json()["playableCount"] == 2
    assert not any("playlist" in q["sql"].lower() for q in queries)

    headers["HTTP_X_VIEWER_COUNTRY"] = "US"
    assert client.get(reverse("genre-selection-counts"), params, **headers).json() == {
        "genreId": str(genre.pk),
        "catalogueCount": 2,
        "playableCount": 1,
    }
    assert (
        client.get(reverse("song-selection"), {**params, "playable": "true", "from": song.pk}, **headers).status_code
        == 404
    )
    assert client.get(reverse("song-selection"), {**params, "from": song.pk}, **headers).status_code == 200
    assert (
        client.get(reverse("genre-selection-counts"), params, HTTP_X_VIEWER_COUNTRY="US").json()["playableCount"] == 2
    )


def _page_sql(statements):
    return next(sql for sql in statements if '"grow_song"' in sql and "LIMIT" in sql)


def _path(sql):
    """How a statement selects the genre's songs: the id array and the probe both use `= ANY(ARRAY(SELECT`."""
    if re.search(r'"grow_song"\."track_id" = ANY\(ARRAY\(\(?SELECT \w\d\."track_id" [^)]*?"genre_id" = ANY', sql):
        return "playable-array"
    if '"grow_song"."track_id" = ANY(ARRAY(' in sql:
        return "array"
    if ") = ANY(ARRAY(" in sql:
        return "probe"
    if '"grow_song"."track_id" IN (SELECT' in sql:
        return "semi"
    raise AssertionError(f"No genre selection in: {sql}")


def _selection_read(route, params, headers):
    """One page of one row, with its statements: the page is the only one ending in `LIMIT 2`."""
    with CaptureQueriesContext(connection) as queries:
        response = APIClient().get(reverse(route), {**params, "page_size": 1}, **headers)
    assert response.status_code == 200, response.content
    statements = [q["sql"] for q in queries]
    page = next(sql for sql in statements if '"grow_song"' in sql and sql.endswith("LIMIT 2"))
    counts = [sql for sql in statements if "count(" in sql.lower() and '"grow_song"' in sql]
    return response.json(), page, counts


def _genre(identity):
    return Genre.objects.get(graph_node__identity=identity)


def _size(node, scope, include_descendants):
    """The selection size as select_songs reads it: annotated on the genre lookup."""
    genres = Genre.objects.filter(graph_node=node).annotate(size=_selection_size(scope, include_descendants))
    return genres.values_list("size", flat=True).get()


@pytest.mark.parametrize(
    "params,expected",
    [
        ({"coverage": "genre_and_subgenres", "subgenres": "all"}, set(ASSIGNMENTS)),
        ({"coverage": "genre_only"}, set()),
        ({"coverage": "genre_and_subgenres", "subgenres": "regional"}, {"french dub", "french reggae"}),
        ({"coverage": "genre_and_subgenres"}, set(ASSIGNMENTS)),
        # Sized for the tree the genre is in (a CASE on its node's state): regional genres refuse this scope.
        ({"coverage": "genre_and_subgenres", "subgenres": "global"}, {"dub"}),
    ],
)
def test_small_selection_pages_through_an_id_array(songs, params, expected):
    reggae = _genre("LOCAL:reggae")
    titles, statements = _song_list(reggae, **params)
    assert titles == expected
    assert "= ANY(ARRAY(SELECT" in _page_sql(statements)


@pytest.mark.parametrize(
    "params",
    [
        {"coverage": "genre_and_subgenres", "subgenres": "all"},
        {"coverage": "genre_and_subgenres", "subgenres": "regional"},
        {"coverage": "genre_and_subgenres"},
    ],
)
def test_large_selection_keeps_the_subquery(songs, monkeypatch, params):
    reggae = _genre("LOCAL:reggae")
    small_titles, _ = _song_list(reggae, **params)
    monkeypatch.setattr(selection, "SMALL_SELECTION_MAX_SONGS", 0)
    titles, statements = _song_list(reggae, **params)
    assert titles == small_titles
    sql = _page_sql(statements)
    assert "= ANY(ARRAY(SELECT" not in sql
    assert "IN (SELECT" in sql


@pytest.mark.parametrize("playable", [None, "true"])
@pytest.mark.parametrize(
    "size,expects_array",
    [(selection.SMALL_SELECTION_MAX_SONGS, True), (selection.SMALL_SELECTION_MAX_SONGS + 1, False)],
)
def test_selection_path_follows_the_catalogue_size(songs, size, expects_array, playable):
    """The fixture cannot hold 300k songs, so the catalogue counts carry the size the threshold reads."""
    reggae = _genre("LOCAL:reggae")
    GenreCatalogueCount.objects.update(tracks_count=0)
    GenreCatalogueCount.objects.filter(genre_id=_genre("LOCAL:dub").pk).update(tracks_count=size)
    sized = Genre.objects.filter(pk=reggae.pk).annotate(size=_parts_size(CriteriaCoverage.AND_DESCENDANTS, None))
    assert sized.values_list("size", flat=True).get() == size
    params = {"coverage": "genre_and_subgenres", **({"playable": playable} if playable else {})}
    titles, statements = _song_list(reggae, **params)
    assert titles == set(ASSIGNMENTS)
    sql = _page_sql(statements)
    # The array marker alone decides the path: the array SQL also holds other IN (SELECT ...) subqueries.
    assert ("= ANY(ARRAY(SELECT" in sql) is expects_array


def test_selection_threshold_is_300k():
    # Reverting to 100k sends 152k-song playable selections back to the semi-join that times out on staging.
    assert selection.SMALL_SELECTION_MAX_SONGS == 300_000


@pytest.mark.parametrize("scope", list(GraphScope))
@pytest.mark.parametrize("include_descendants", [True, False])
def test_selection_size_matches_selected_attributions(songs, scope, include_descendants):
    for node in GenreGraphNode.objects.filter(is_active=True, grow_criteria__isnull=False):
        expected = selected_attributions(node=node, scope=scope, include_descendants=include_descendants).count()
        assert _size(node, scope, include_descendants) == expected, node.identity


def test_selection_size_follows_a_moved_song(songs):
    reggae = GenreGraphNode.objects.get(identity="LOCAL:reggae")
    before = _size(reggae, GraphScope.EXTENDED, True)
    current = reference_dataset()
    write_song_attributions(
        song_id=songs["dub"].pk,
        attributions={"LOCAL:france": [PROVENANCE]},
        expected_revision=current.revision,
        expected_membership_revision=current.membership_revision,
        expected_assignment_revision=assignment_revision(songs["dub"].pk),
    )
    assert _size(reggae, GraphScope.EXTENDED, True) == before - 1


@pytest.mark.parametrize(
    "coverage,subgenres",
    [
        (CriteriaCoverage.AND_DESCENDANTS, None),
        (CriteriaCoverage.AND_DESCENDANTS, "global"),
        (CriteriaCoverage.AND_DESCENDANTS, "regional"),
        (CriteriaCoverage.AND_DESCENDANTS, "all"),
        (CriteriaCoverage.ONLY, None),
    ],
)
def test_parts_size_sums_the_parts_of_the_genre_tree(songs, coverage, subgenres):
    states = set()
    for genre in Genre.objects.filter(graph_node__is_active=True).select_related("graph_node"):
        node = genre.graph_node
        tree = "global" if node.state == "global" else "regional"
        try:
            parts = _selection_parts(coverage, subgenres, tree)
        except ValidationError:
            parts = []
        expected = sum(
            selected_attributions(node=node, scope=scope, include_descendants=include).count()
            for scope, include in parts
        )
        size = Genre.objects.filter(pk=genre.pk).annotate(size=_parts_size(coverage, subgenres))
        assert size.values_list("size", flat=True).get() == expected, (node.identity, tree)
        states.add(tree)
    assert states == {"global", "regional"}


ATTRIBUTION = GenreGraphAttribution._meta.db_table


def _plan_nodes(node):
    yield node
    for child in node.get("Plans", []):
        yield from _plan_nodes(child)


def _vacuum_until_all_visible(table):
    """VACUUM succeeds without marking pages all-visible while another backend holds an older snapshot (#932)."""
    deadline = time.monotonic() + 30
    quoted = connection.ops.quote_name(table)
    with connection.cursor() as cursor:
        while True:
            # Autocommit (transaction=True): VACUUM cannot run inside a transaction block.
            cursor.execute(f"VACUUM (ANALYZE) {quoted}")
            cursor.execute("SELECT relpages, relallvisible FROM pg_class WHERE oid = %s::regclass", [quoted])
            pages, all_visible = cursor.fetchone()
            if pages == all_visible:
                return
            if time.monotonic() > deadline:
                pytest.fail(f"{table}: only {all_visible} of {pages} pages all-visible after 30 s")
            time.sleep(0.1)


def test_vacuum_waits_for_an_older_snapshot(songs):
    quoted = connection.ops.quote_name(ATTRIBUTION)
    with psycopg.connect(**connection.get_connection_params()) as holder:
        holder.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        holder.execute("SELECT 1")
        with connection.cursor() as cursor:
            # New row versions, which the held snapshot cannot see.
            cursor.execute(f"UPDATE {quoted} SET track_id = track_id")
        release = threading.Timer(1, holder.rollback)
        release.start()
        try:
            _vacuum_until_all_visible(ATTRIBUTION)
        finally:
            release.join()
    with connection.cursor() as cursor:
        cursor.execute("SELECT relallvisible = relpages FROM pg_class WHERE oid = %s::regclass", [quoted])
        assert cursor.fetchone() == (True,)


def test_small_selection_reads_attributions_from_an_index_only_scan(songs):
    """Cold, each attribution heap page is a random read: a mid-size genre took 17 s on staging (#732)."""
    _, statements = _song_list(_genre("LOCAL:reggae"), coverage="genre_and_subgenres", subgenres="all")
    sql = _page_sql(statements)
    _vacuum_until_all_visible(ATTRIBUTION)
    with transaction.atomic(), connection.cursor() as cursor:
        # The fixture has a handful of rows, where a sequential or bitmap scan legitimately wins.
        cursor.execute("SET LOCAL enable_seqscan = off")
        cursor.execute("SET LOCAL enable_bitmapscan = off")
        cursor.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {sql}")
        plan = cursor.fetchone()[0][0]["Plan"]
    scans = [node for node in _plan_nodes(plan) if node.get("Relation Name") == ATTRIBUTION]
    assert scans, plan
    assert all(
        node["Node Type"] == "Index Only Scan"
        and node["Index Name"] == "graph_attribution_node_cover"
        and node["Heap Fetches"] == 0
        for node in scans
    ), plan


@pytest.mark.parametrize("country", [None, "FR", "US"])
def test_grouped_counts_match_single_genre_counts_per_viewer_country(songs, settings, country):
    # Characterization for #827: the exact grouped counts must keep matching the single-genre oracle while the
    # aggregation changes. Covers unknown, allowed-only and blocked regions through the trusted viewer header.
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    songs["french dub"].youtube_region_restriction = {"mode": "allowed", "countries": ["FR"]}
    songs["french dub"].save(update_fields=["youtube_region_restriction"])
    rebuild_genre_selection_counts()
    headers = {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted"} if country else {}
    if country:
        headers["HTTP_X_VIEWER_COUNTRY"] = country
    client = APIClient()
    grouped = client.get(reverse("genre-grouped-selection-counts"), **headers)
    assert grouped.status_code == 200
    assert grouped.json()["results"]
    for result in grouped.json()["results"]:
        genre = result["genreId"] or "genreless"
        single = client.get(reverse("genre-selection-counts"), {"genre": genre}, **headers)
        assert single.json()["catalogueCount"] == result["catalogueCount"]
        assert single.json()["playableCount"] == result["playableCount"]


@pytest.mark.parametrize("country", [None, "FR", "US"])
def test_grouped_counts_match_single_genre_counts_under_negative_buckets(songs, settings, country):
    # Blocked policies give negative country adjustments on a node bucket and on the genreless (NULL) bucket. Inactive
    # nodes are not covered: the database refuses to deactivate a node that still holds attributions, so no inactive
    # bucket is ever populated.
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    songs["french dub"].youtube_region_restriction = {"mode": "blocked", "countries": ["US"]}
    songs["french dub"].save(update_fields=["youtube_region_restriction"])
    songs["unassigned"].youtube_region_restriction = {"mode": "blocked", "countries": ["FR"]}
    songs["unassigned"].save(update_fields=["youtube_region_restriction"])
    rebuild_genre_selection_counts()
    headers = {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted"} if country else {}
    if country:
        headers["HTTP_X_VIEWER_COUNTRY"] = country
    client = APIClient()
    grouped = client.get(reverse("genre-grouped-selection-counts"), **headers)
    assert grouped.status_code == 200
    assert grouped.json()["results"]
    for result in grouped.json()["results"]:
        genre = result["genreId"] or "genreless"
        single = client.get(reverse("genre-selection-counts"), {"genre": genre}, **headers)
        assert single.json()["catalogueCount"] == result["catalogueCount"]
        assert single.json()["playableCount"] == result["playableCount"]


@pytest.mark.parametrize("country", [None, "FR", "US"])
@pytest.mark.parametrize("with_songs", [True, False])
def test_grouped_counts_match_single_genre_counts_for_an_artist(songs, settings, with_songs, country):
    # #845: the artist path rolls up in SQL too; an artist without songs must yield zeros, not an error on empty lists.
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    artist = ModelFixtureFactory(None).create_artist("Rollup parity artist")
    if with_songs:
        songs["dub"].artists.add(artist)
        songs["french dub"].artists.add(artist)
    rebuild_genre_selection_counts()
    headers = {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted"}
    if country:
        headers["HTTP_X_VIEWER_COUNTRY"] = country
    client = APIClient()
    grouped = client.get(reverse("genre-grouped-selection-counts"), {"artist": artist.pk}, **headers)
    assert grouped.status_code == 200
    assert grouped.json()["results"]
    for result in grouped.json()["results"]:
        genre = result["genreId"] or "genreless"
        single = client.get(reverse("genre-selection-counts"), {"genre": genre, "artist": artist.pk}, **headers)
        assert single.json()["catalogueCount"] == result["catalogueCount"]
        assert single.json()["playableCount"] == result["playableCount"]
    if not with_songs:
        assert all(result["catalogueCount"] == 0 for result in grouped.json()["results"])


def test_grouped_counts_do_not_scan_song_tables(songs):
    # Publish outside the capture: the request must read the buckets, not rebuild them.
    rebuild_genre_selection_counts()
    client = APIClient()
    with CaptureQueriesContext(connection) as queries:
        assert client.get(reverse("genre-grouped-selection-counts")).status_code == 200
    song_tables = (
        '"grow_song"',
        '"the_music_tree_genre_kit_track"',
        '"the_music_tree_genre_kit_genregraphattribution"',
    )
    assert not [q["sql"] for q in queries if any(table in q["sql"] for table in song_tables)]


@pytest.mark.parametrize("country", ["FR", "US"])
def test_playback_total_comes_from_the_projection_not_a_song_recount(songs, settings, country):
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    songs["french dub"].youtube_region_restriction = {"mode": "allowed", "countries": ["FR"]}
    songs["french dub"].save(update_fields=["youtube_region_restriction"])
    genre = _genre("LOCAL:dub")
    params = {"genre": genre.pk, "subgenres": "extended", "playable": "true", "with_total": "true", "page_size": 1}
    headers = {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted", "HTTP_X_VIEWER_COUNTRY": country}
    rebuild_genre_selection_counts()
    client = APIClient()
    listed = client.get(reverse("song-selection"), {**params, "with_total": "false", "page_size": 100}, **headers)
    playable_ids = [row["uuid"] for row in listed.json()["results"]]
    assert len(playable_ids) == (2 if country == "FR" else 1)

    with CaptureQueriesContext(connection) as queries:
        first = client.get(reverse("song-selection"), params, **headers)
    assert first.json()["overallTotal"] == len(playable_ids)
    assert not any("count(" in q["sql"].lower() and "grow_song" in q["sql"].lower() for q in queries.captured_queries)

    for index, anchor in enumerate(playable_ids):
        response = client.get(reverse("song-selection"), {**params, "from": anchor}, **headers)
        assert response.json()["overallTotal"] == len(playable_ids) - index, (country, index)


def _playable_dub_setup(songs, settings, country):
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    songs["french dub"].youtube_region_restriction = {"mode": "allowed", "countries": ["FR"]}
    songs["french dub"].save(update_fields=["youtube_region_restriction"])
    genre = _genre("LOCAL:dub")
    params = {"genre": genre.pk, "subgenres": "extended", "playable": "true", "with_total": "true", "page_size": 1}
    headers = {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted", "HTTP_X_VIEWER_COUNTRY": country}
    client = APIClient()
    listed = client.get(reverse("song-selection"), {**params, "with_total": "false", "page_size": 100}, **headers)
    return client, params, headers, [row["uuid"] for row in listed.json()["results"]]


@pytest.mark.parametrize("playable", [None, "true", "false"])
@pytest.mark.parametrize("broken", ["unavailable", "disagrees"])
def test_selection_total_is_counted_without_a_usable_projection(songs, settings, monkeypatch, broken, playable):
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    songs["french dub"].youtube_region_restriction = {"mode": "allowed", "countries": ["FR"]}
    songs["french dub"].save(update_fields=["youtube_region_restriction"])
    params = {"genre": _genre("LOCAL:reggae").pk, "subgenres": "extended"}
    if playable is not None:
        params["playable"] = playable
    headers = {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted", "HTTP_X_VIEWER_COUNTRY": "US"}
    rebuild_genre_selection_counts()

    def projection(**_):
        if broken == "unavailable":
            raise GenreSelectionCountsUnavailable
        return (0, 0)

    monkeypatch.setattr("grow.genre_graph.song_selection.projected_selection_counts", projection)
    monkeypatch.setattr("grow.genre_graph.song_selection.UUID_MIDPOINT", UUID(int=2**128 - 1))
    client = APIClient()
    ids = [row["uuid"] for row in client.get(reverse("song-selection"), params, **headers).json()["results"]]
    assert ids
    # A disagreeing projection is only detected from an anchor.
    anchors = ids if broken == "disagrees" else [None, *ids]
    for anchor in anchors:
        query = {**params, "with_total": "true", **({"from": anchor} if anchor else {})}
        response = client.get(reverse("song-selection"), query, **headers)
        assert response.json()["overallTotal"] == len(ids) - (ids.index(anchor) if anchor else 0), anchor


@pytest.mark.parametrize("country", ["FR", "US"])
def test_playback_total_counts_live_without_the_projection(songs, settings, monkeypatch, country):
    client, params, headers, playable_ids = _playable_dub_setup(songs, settings, country)

    def unavailable(**_):
        raise GenreSelectionCountsUnavailable

    monkeypatch.setattr("grow.genre_graph.song_selection.projected_selection_counts", unavailable)
    first = client.get(reverse("song-selection"), params, **headers)
    assert first.json()["overallTotal"] == len(playable_ids)
    for index, anchor in enumerate(playable_ids):
        response = client.get(reverse("song-selection"), {**params, "from": anchor}, **headers)
        assert response.json()["overallTotal"] == len(playable_ids) - index, (country, index)


def _membership_counts(statements):
    return [sql for sql in statements if "count(" in sql.lower() and '"grow_song"."genre_id" = ANY(ARRAY(' in sql]


@pytest.mark.parametrize("country", ["FR", "US", None])
def test_playback_total_past_any_anchor_counts_predecessors_on_the_genre_column(songs, settings, monkeypatch, country):
    """#956: a deep anchor neither caps the predecessors nor falls back to a count of the whole selection."""
    client, params, headers, playable_ids = _playable_dub_setup(songs, settings, country or "")
    rebuild_genre_selection_counts()
    monkeypatch.setattr(selection, "SMALL_SELECTION_MAX_SONGS", 0)
    selection._fits_id_array.cache_clear()
    monkeypatch.setattr("grow.genre_graph.song_selection.UUID_MIDPOINT", UUID(int=2**128 - 1))
    for index, anchor in enumerate(playable_ids):
        with CaptureQueriesContext(connection) as queries:
            response = client.get(reverse("song-selection"), {**params, "from": anchor}, **headers)
        assert response.json()["overallTotal"] == len(playable_ids) - index, (country, index)
        statements = [q["sql"] for q in queries]
        song_counts = [sql for sql in statements if "count(" in sql.lower() and '"grow_song"' in sql]
        assert len(song_counts) == 1
        assert song_counts == _membership_counts(statements)
        assert '"grow_song"."track_id" < ' in song_counts[0]


@pytest.mark.parametrize(
    "coverage,subgenres",
    [
        ("genre_only", None),
        ("genre_and_subgenres", "all"),
        ("genre_and_subgenres", "global"),
        ("genre_and_subgenres", "regional"),
        (None, "extended"),
        (None, "restricted"),
        (None, "expressions"),
    ],
)
@pytest.mark.parametrize("genre", ["LOCAL:dub", "LOCAL:reggae", "LOCAL:french-dub"])
def test_membership_genre_selection_matches_the_attribution_selection(songs, genre, coverage, subgenres):
    kwargs = {
        "genre_id": _genre(genre).pk,
        "coverage": parse_coverage(coverage),
        "subgenres": subgenres,
    }

    def ids(select, **extra):
        try:
            return set(select(Song.objects.all(), **kwargs, **extra).values_list("pk", flat=True))
        except ValidationError as error:
            return error.detail

    expected = ids(selection.select_songs, use_legacy_size=False)
    assert ids(selection.select_songs_by_membership_genre) == expected
    try:
        attributed = set(selection.selected_genre_attributions(**kwargs).values_list("track_id", flat=True))
    except ValidationError as error:
        attributed = error.detail
    assert attributed == expected


def test_playable_genre_count_reads_the_partial_index(songs):
    with connection.cursor() as cursor:
        cursor.execute("VACUUM (ANALYZE) grow_song")
    queryset = selection.select_songs_by_membership_genre(
        Song.objects.all(),
        genre_id=_genre("LOCAL:reggae").pk,
        coverage=parse_coverage(None),
        subgenres="extended",
    )
    queryset = with_region_status(queryset, "FR").filter(attemptable("FR")).values("pk")
    sql, params = queryset.query.sql_with_params()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL enable_seqscan = off")
        cursor.execute("SET LOCAL enable_bitmapscan = off")
        cursor.execute(f"EXPLAIN {sql}", params)
        plan = "\n".join(row[0] for row in cursor.fetchall())
    assert "Index Only Scan using grow_song_playable_genre_idx on grow_song" in plan


def test_selection_count_reads_the_attribution_index(songs):
    queryset = selection.selected_genre_attributions(
        genre_id=_genre("LOCAL:reggae").pk, coverage=parse_coverage(None), subgenres="extended"
    ).filter(track_id__gte=UUID(int=0))
    sql, params = queryset.values("track_id").query.sql_with_params()
    _vacuum_until_all_visible(ATTRIBUTION)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL enable_seqscan = off")
        cursor.execute("SET LOCAL enable_bitmapscan = off")
        cursor.execute(f"EXPLAIN {sql}", params)
        plan = "\n".join(row[0] for row in cursor.fetchall())
    assert "Index Only Scan using graph_attribution_node_cover" in plan


def test_playback_total_counts_live_when_the_projection_disagrees_with_the_rows(songs, settings, monkeypatch):
    # A predecessor only exists in the FR selection: the projection (0 playable) then yields a negative remainder.
    client, params, headers, playable_ids = _playable_dub_setup(songs, settings, "FR")
    rebuild_genre_selection_counts()
    monkeypatch.setattr("grow.genre_graph.song_selection.projected_selection_counts", lambda **_: (0, 0))
    response = client.get(reverse("song-selection"), {**params, "from": playable_ids[1]}, **headers)
    assert response.json()["overallTotal"] == len(playable_ids) - 1


@pytest.mark.parametrize("midpoint", [UUID(int=0), UUID(int=2**128 - 1)], ids=["from-anchor", "before-anchor"])
@pytest.mark.parametrize("country", ["FR", "US", None])
@pytest.mark.parametrize("playable", [None, "true", "false"])
def test_selection_total_equals_the_listed_songs(songs, settings, monkeypatch, playable, country, midpoint):
    """#993: every total equals the listing, from either side of the anchor, without counting through the semi-join."""
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    songs["french dub"].youtube_region_restriction = {"mode": "allowed", "countries": ["FR"]}
    songs["french dub"].save(update_fields=["youtube_region_restriction"])
    songs["french reggae"].youtube_video_id = None
    songs["french reggae"].save(update_fields=["youtube_video_id"])
    params = {"genre": _genre("LOCAL:reggae").pk, "subgenres": "extended"}
    if playable is not None:
        params["playable"] = playable
    headers = {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted", "HTTP_X_VIEWER_COUNTRY": country or ""}
    rebuild_genre_selection_counts()
    monkeypatch.setattr(selection, "SMALL_SELECTION_MAX_SONGS", 0)
    selection._fits_id_array.cache_clear()
    monkeypatch.setattr("grow.genre_graph.song_selection.UUID_MIDPOINT", midpoint)
    client = APIClient()
    listed = client.get(reverse("song-selection"), {**params, "page_size": 100}, **headers)
    ids = [row["uuid"] for row in listed.json()["results"]]
    assert ids
    for index, anchor in enumerate([None, *ids]):
        query = {**params, "with_total": "true", "page_size": 1}
        if anchor is not None:
            query["from"] = anchor
        with CaptureQueriesContext(connection) as queries:
            response = client.get(reverse("song-selection"), query, **headers)
        assert response.json()["overallTotal"] == len(ids) - max(index - 1, 0), anchor
        assert not [sql for sql in _count_statements(queries) if '"grow_song"."track_id" IN (SELECT' in sql]


def _genreless_setup(songs, settings):
    """Genreless songs with a video, without one and restricted to FR, next to the attributed ones."""
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    factory = ModelFixtureFactory(None)
    factory.create_song("silent", None, youtube_video_id=None)
    factory.create_song("french only", None, youtube_region_restriction={"mode": "allowed", "countries": ["FR"]})


def _genreless_titles(country, playable):
    songs = Song.objects.exclude(pk__in=effective_attributions(key=DATASET_KEY).values("track_id"))
    if playable is not None:
        songs = with_region_status(songs, country)
        songs = songs.filter(attemptable(country)) if playable == "true" else songs.exclude(attemptable(country))
    return [song.title for song in songs.order_by("pk")]


@pytest.mark.parametrize("playable", [None, "true", "false"])
def test_genreless_page_reads_the_genre_column(songs, playable):
    """#995: `NOT IN` over the attributions cannot be an anti-join, so the whole catalogue was rescanned per song."""
    params = {"genre": "genreless", **({"playable": playable} if playable else {})}
    _, page, _ = _selection_read("song-selection", params, {})
    assert '"grow_song"."genre_id" IS NULL' in page
    assert '"grow_song"."track_id" IN (SELECT' not in page


@pytest.mark.parametrize("midpoint", [UUID(int=0), UUID(int=2**128 - 1)], ids=["from-anchor", "before-anchor"])
@pytest.mark.parametrize("country", ["FR", "US", None])
@pytest.mark.parametrize("playable", [None, "true", "false"])
def test_genreless_selection_lists_and_totals_the_unattributed_songs(
    songs, settings, monkeypatch, playable, country, midpoint
):
    _genreless_setup(songs, settings)
    rebuild_genre_selection_counts()
    monkeypatch.setattr("grow.genre_graph.song_selection.UUID_MIDPOINT", midpoint)
    params = {"genre": "genreless", **({"playable": playable} if playable else {})}
    headers = {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted", "HTTP_X_VIEWER_COUNTRY": country or ""}
    client = APIClient()
    listed = client.get(reverse("song-selection"), {**params, "page_size": 100}, **headers).json()["results"]
    assert [row["title"] for row in listed] == _genreless_titles(country, playable)
    ids = [row["uuid"] for row in listed]
    assert ids
    for index, anchor in enumerate([None, *ids]):
        query = {**params, "with_total": "true", "page_size": 1, **({"from": anchor} if anchor else {})}
        response = client.get(reverse("song-selection"), query, **headers)
        assert response.json()["overallTotal"] == len(ids) - max(index - 1, 0), anchor


@pytest.mark.parametrize("genre", ["genreless", " genreless "])
def test_genreless_total_is_taken_from_the_projection(songs, genre):
    # A padded value passes the filterset as genreless.
    rebuild_genre_selection_counts()
    with CaptureQueriesContext(connection) as queries:
        response = APIClient().get(reverse("song-selection"), {"genre": genre, "with_total": "true", "page_size": 1})
    assert response.json()["overallTotal"] == 1
    assert not [sql for sql in _count_statements(queries) if '"grow_song"' in sql]


@pytest.mark.parametrize("playable", [None, "true", "false"])
def test_genreless_total_is_counted_without_a_usable_projection(songs, settings, monkeypatch, playable):
    _genreless_setup(songs, settings)

    def unavailable(**_):
        raise GenreSelectionCountsUnavailable

    monkeypatch.setattr("grow.genre_graph.song_selection.projected_selection_counts", unavailable)
    params = {"genre": "genreless", "with_total": "true", **({"playable": playable} if playable else {})}
    response = APIClient().get(reverse("song-selection"), params)
    assert response.json()["overallTotal"] == len(_genreless_titles(None, playable))


@pytest.mark.parametrize("extra", [{"coverage": "direct"}, {"subgenres": "extended"}])
def test_genreless_total_refuses_genre_options(songs, extra):
    params = {"genre": "genreless", "with_total": "true", **extra}
    assert APIClient().get(reverse("song-selection"), params).status_code == 400


@pytest.mark.parametrize("extra", [{"playable_first": "true"}, {"ordering": "title"}, {"ordering": "-albumYear"}])
def test_selection_total_is_the_whole_selection_on_every_page(songs, extra):
    rebuild_genre_selection_counts()
    client = APIClient()
    params = {"genre": _genre("LOCAL:reggae").pk, "subgenres": "extended", "with_total": "true", "page_size": 1}
    with CaptureQueriesContext(connection) as queries:
        first = client.get(reverse("song-selection"), {**params, **extra})
        second = client.get(first.json()["next"])
    assert first.json()["overallTotal"] == second.json()["overallTotal"] == 3
    assert not [sql for sql in _count_statements(queries) if '"grow_song"' in sql]


@pytest.mark.parametrize("ordering", ["title", "-albumYear"])
def test_selection_total_from_an_anchor_in_another_ordering_is_the_remainder(songs, ordering):
    rebuild_genre_selection_counts()
    client = APIClient()
    params = {"genre": _genre("LOCAL:reggae").pk, "subgenres": "extended", "ordering": ordering}
    ids = [row["uuid"] for row in client.get(reverse("song-selection"), params).json()["results"]]
    for index, anchor in enumerate(ids):
        response = client.get(reverse("song-selection"), {**params, "with_total": "true", "from": anchor})
        assert response.json()["overallTotal"] == len(ids) - index


def _count_statements(queries):
    return [q["sql"] for q in queries if "count(" in q["sql"].lower()]


@pytest.mark.parametrize("country", ["FR", "US"])
def test_playback_total_ignores_a_blank_from(songs, settings, country):
    client, params, headers, playable_ids = _playable_dub_setup(songs, settings, country)
    rebuild_genre_selection_counts()
    response = client.get(reverse("song-selection"), {**params, "from": ""}, **headers)
    assert response.status_code == 200
    assert response.json()["overallTotal"] == len(playable_ids)


@pytest.mark.parametrize("playable", [None, "true"])
def test_large_selection_counts_apart_from_the_probe_page(songs, settings, monkeypatch, playable):
    """A count walking the probe would read the whole song table: it has its own queryset."""
    _, params, headers, playable_ids = _playable_dub_setup(songs, settings, "FR")
    rebuild_genre_selection_counts()
    monkeypatch.setattr(selection, "SMALL_SELECTION_MAX_SONGS", 0)
    monkeypatch.setattr(selection, "SPARSE_PLAYABLE_MAX_SONGS", -1)
    selection._fits_id_array.cache_clear()
    monkeypatch.setattr("grow.genre_graph.song_selection.projected_selection_counts", lambda **_: (0, 0))
    if playable is None:
        del params["playable"]
    body, page, counts = _selection_read("song-selection", {**params, "from": playable_ids[1]}, headers)
    assert body["overallTotal"] == len(playable_ids) - 1
    # The projection disagrees: all songs are counted on the attributions, playable ones on the genre column.
    if playable is None:
        assert counts == []
    else:
        live = [sql for sql in counts if '"grow_song"."track_id" < ' not in sql]
        assert live == _membership_counts(live) and len(live) == 1
    assert _path(page) == "probe"


@pytest.mark.parametrize("route", ["song-selection", "song-list"])
def test_from_in_pk_order_seeks_on_the_primary_key(songs, route):
    """`track_id > A OR ... OR track_id IS NULL` cannot use an index range and walks the table from its start."""
    anchor = str(sorted((songs["dub"].pk, songs["french dub"].pk))[1])
    params = {"genre": str(_genre("LOCAL:dub").pk), "subgenres": "extended", "with_total": "false", "from": anchor}
    body, page, _ = _selection_read(route, params, {})
    assert [row["uuid"] for row in body["results"]] == [anchor]
    assert '"grow_song"."track_id" >= ' in page
    assert '"track_id" IS NULL' not in page


def _walk(client, params, headers):
    """Every page of a selection, one song each: their ids and `next` links."""
    response = client.get(reverse("song-selection"), params, **headers)
    pages = []
    while True:
        assert response.status_code == 200, response.content
        body = response.json()
        pages.append(([row["uuid"] for row in body["results"]], body["next"]))
        if body["next"] is None:
            return pages
        response = client.get(body["next"], **headers)


def _sparse_setup(songs, settings, country):
    """Reggae's songs: one unplayable, one allowed in FR only, one playable everywhere."""
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    songs["dub"].youtube_video_id = None
    songs["dub"].save(update_fields=["youtube_video_id"])
    songs["french dub"].youtube_region_restriction = {"mode": "allowed", "countries": ["FR"]}
    songs["french dub"].save(update_fields=["youtube_region_restriction"])
    rebuild_genre_selection_counts()
    selection._playable_count.cache_clear()
    headers = {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted", "HTTP_X_VIEWER_COUNTRY": country} if country else {}
    params = {"genre": _genre("LOCAL:reggae").pk, "subgenres": "extended", "page_size": 1}
    return APIClient(), params, headers


@pytest.mark.parametrize("country", ["FR", "US", None])
@pytest.mark.parametrize("part", ["playable", "playable_first"])
def test_sparse_and_dense_plans_return_the_same_pages(songs, settings, monkeypatch, country, part):
    client, params, headers = _sparse_setup(songs, settings, country)
    params[part] = "true"
    sparse = _walk(client, params, headers)

    monkeypatch.setattr(selection, "SPARSE_PLAYABLE_MAX_SONGS", -1)
    assert _walk(client, params, headers) == sparse
    assert [ids for ids, _ in sparse if ids]
    # A cursor issued by one plan continues in the other.
    if sparse[0][1]:
        assert client.get(sparse[0][1], **headers).json()["results"][0]["uuid"] == sparse[1][0][0]
    if part == "playable":
        anchor = sparse[-1][0][0]
        dense_from = _walk(client, {**params, "from": anchor}, headers)
        monkeypatch.setattr(selection, "SPARSE_PLAYABLE_MAX_SONGS", 5_000)
        assert _walk(client, {**params, "from": anchor}, headers) == dense_from


@pytest.mark.parametrize("small_selection_max", [300_000, 0])
def test_playable_page_plan_follows_the_playable_count(songs, settings, monkeypatch, small_selection_max):
    _, params, headers = _sparse_setup(songs, settings, "FR")
    monkeypatch.setattr(selection, "SMALL_SELECTION_MAX_SONGS", small_selection_max)
    selection._fits_id_array.cache_clear()

    def path():
        _, page, _ = _selection_read("song-selection", {**params, "playable": "true"}, headers)
        return _path(page)

    # Two songs are playable somewhere: the FR-only one and the unrestricted one.
    monkeypatch.setattr(selection, "SPARSE_PLAYABLE_MAX_SONGS", 2)
    assert path() == "playable-array"
    monkeypatch.setattr(selection, "SPARSE_PLAYABLE_MAX_SONGS", 1)
    assert path() == ("array" if small_selection_max else "probe")


def test_playable_count_is_read_once_per_period(songs, settings, monkeypatch):
    _, params, headers = _sparse_setup(songs, settings, "FR")
    now = [0.0]
    monkeypatch.setattr(selection.time, "monotonic", lambda: now[0])
    reads = []

    def counts(**_):
        reads.append(1)
        if len(reads) == 1:
            raise GenreSelectionCountsUnavailable
        return 3, 2 if len(reads) == 2 else 5_001

    monkeypatch.setattr(selection, "projected_selection_counts", counts)

    def path():
        _, page, _ = _selection_read("song-selection", {**params, "playable": "true"}, headers)
        return _path(page)

    # An unavailable projection is not remembered.
    assert [path(), path(), path()] == ["array", "playable-array", "playable-array"]
    assert len(reads) == 2
    now[0] = selection.PLAYABLE_COUNT_TTL_SECONDS
    assert path() == "array"
    assert len(reads) == 3


def test_playable_page_keeps_the_current_plan_without_the_projection(songs, settings, monkeypatch):
    _, params, headers = _sparse_setup(songs, settings, "FR")

    def unavailable(**_):
        raise GenreSelectionCountsUnavailable

    monkeypatch.setattr(selection, "projected_selection_counts", unavailable)
    _, page, _ = _selection_read("song-selection", {**params, "playable": "true"}, headers)
    assert _path(page) == "array"


@pytest.mark.parametrize("small_selection_max", [300_000, 0])
@pytest.mark.parametrize("ordering", ["title", "-albumYear"])
def test_sparse_ordered_playable_page_uses_the_playable_plan(
    songs, settings, monkeypatch, ordering, small_selection_max
):
    _, params, headers = _sparse_setup(songs, settings, "FR")
    monkeypatch.setattr(selection, "SMALL_SELECTION_MAX_SONGS", small_selection_max)
    selection._fits_id_array.cache_clear()
    # Ordered pages have their own, higher limit: two songs are playable here.
    monkeypatch.setattr(selection, "SPARSE_PLAYABLE_MAX_SONGS", -1)

    def path():
        _, page, _ = _selection_read("song-selection", {**params, "playable": "true", "ordering": ordering}, headers)
        return _path(page)

    monkeypatch.setattr(selection, "SPARSE_PLAYABLE_ORDERED_MAX_SONGS", 2)
    assert path() == "playable-array"
    monkeypatch.setattr(selection, "SPARSE_PLAYABLE_ORDERED_MAX_SONGS", 1)
    assert path() == ("array" if small_selection_max else "semi")


@pytest.mark.parametrize("extra", [{"playable": "false"}, {}], ids=["unplayable", "all"])
def test_other_pages_do_not_use_the_playable_plan(songs, settings, extra):
    _, params, headers = _sparse_setup(songs, settings, "FR")
    _, page, _ = _selection_read("song-selection", {**params, **extra}, headers)
    assert _path(page) == "array"


def test_playable_first_reads_only_its_playable_part_with_the_playable_plan(songs, settings):
    client, params, headers = _sparse_setup(songs, settings, "FR")
    with CaptureQueriesContext(connection) as queries:
        response = client.get(
            reverse("song-selection"), {**params, "page_size": 100, "playable_first": "true"}, **headers
        )
    assert response.status_code == 200
    pages = [q["sql"] for q in queries if '"grow_song"' in q["sql"] and q["sql"].endswith(("LIMIT 101", "LIMIT 99"))]
    assert [_path(sql) for sql in pages] == ["playable-array", "array"]


def test_sparse_playable_page_reads_the_partial_index(songs, settings):
    _, params, headers = _sparse_setup(songs, settings, "FR")
    with connection.cursor() as cursor:
        cursor.execute("VACUUM (ANALYZE) grow_song")
    _, page, _ = _selection_read("song-selection", {**params, "playable": "true"}, headers)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL enable_seqscan = off")
        cursor.execute("SET LOCAL enable_bitmapscan = off")
        cursor.execute(f"EXPLAIN {page}")
        plan = "\n".join(row[0] for row in cursor.fetchall())
    assert "Index Only Scan using grow_song_playable_genre_idx on grow_song" in plan


def test_selection_page_reads_the_genre_without_attribution_queries(songs):
    queryset = SelectionSongSerializer.setup_queryset(Song.objects.filter(pk__in=[s.pk for s in songs.values()]))
    with CaptureQueriesContext(connection) as queries:
        rows = SelectionSongSerializer(queryset, many=True).data
    genres = {row["title"]: row["genre"] and row["genre"]["uuid"] for row in rows}
    assert genres == {
        **{name: str(_genre(identity).uuid) for name, identity in ASSIGNMENTS.items()},
        "unassigned": None,
    }
    assert not [q["sql"] for q in queries if "genregraphattribution" in q["sql"]]


def test_intersection_overview_songs_count_from_both_the_country_and_the_identity(songs, payload):
    country = "LOCAL:region-q1041"
    identity = "LOCAL:identity-francophonie-main"
    intersection = "LOCAL:intersection-q1041-francophonie-main"
    unrelated = "LOCAL:other-senegalese-genre"
    mapping = {genre.graph_node.identity: str(genre.pk) for genre in Genre.objects.select_related("graph_node")}
    mapping.update(dict.fromkeys((country, identity, intersection, unrelated)))
    payload["nodes"] += [
        {"id": country, "name": "Music of Senegal", "isOverview": True, "isUmbrella": True},
        {"id": identity, "name": "Music of the Francophonie", "isOverview": True, "isUmbrella": True},
        {"id": intersection, "name": "Music of Francophone Senegal", "isOverview": True, "isUmbrella": False},
        {"id": unrelated, "name": "Other Senegalese genre", "isOverview": False, "isUmbrella": False},
    ]
    relation = next(row for row in payload["relations"] if row["childId"] == "LOCAL:france")
    payload["relations"] += [
        {**relation, "childId": country},
        {**relation, "childId": identity},
        {**relation, "childId": intersection, "parentId": country},
        {**relation, "childId": intersection, "parentId": identity},
        {**relation, "childId": unrelated, "parentId": country},
    ]
    dataset = import_graph(payload, mapping, reference_dataset().revision)

    def titles(node):
        response = APIClient().get(reverse("song-selection"), {"genre": _genre(node).pk, "subgenres": "extended"})
        assert response.status_code == 200, response.content
        return [row["title"] for row in response.json()["results"]]

    assert titles(country) == titles(identity) == titles(intersection) == []

    factory = ModelFixtureFactory(None)
    for node, title in ((unrelated, "unrelated"), (intersection, "intersection")):
        song = factory.create_song(title, None)
        dataset = write_song_attributions(
            song_id=song.pk,
            attributions={node: [PROVENANCE]},
            expected_revision=dataset.revision,
            expected_membership_revision=dataset.membership_revision,
            expected_assignment_revision=assignment_revision(song.pk),
        )

    assert sorted(titles(country)) == ["intersection", "unrelated"]
    assert titles(identity) == titles(intersection) == ["intersection"]


ORDERED = ("title", "-title", "albumYear", "-albumYear")


def _ordered_setup(songs, monkeypatch):
    """Four reggae songs A<B<C<D by id, A and B of 2000, C and D undated, with tied and over-long titles."""
    # The walks read far more pages than an anonymous client may.
    monkeypatch.setattr(SongsListThrottle, "allow_request", lambda *_: True)
    extra = ModelFixtureFactory(None).create_song("extra", None)
    dataset = reference_dataset()
    write_song_attributions(
        song_id=extra.pk,
        attributions={"LOCAL:dub": [PROVENANCE]},
        expected_revision=dataset.revision,
        expected_membership_revision=dataset.membership_revision,
        expected_assignment_revision=assignment_revision(extra.pk),
    )
    ordered = sorted([songs["dub"], songs["french dub"], songs["french reggae"], extra], key=lambda song: song.pk)
    for song, title, year in zip(ordered, ("same", "same", "é" * 1500, "a"), (2000, 2000, None, None), strict=True):
        Song.objects.filter(pk=song.pk).update(title=title, first_release_year=year)
    Song.objects.filter(pk=ordered[3].pk).update(youtube_video_id=None)
    rebuild_genre_selection_counts()
    return [str(song.pk) for song in ordered]


def _large(monkeypatch, *, few_playable=False):
    monkeypatch.setattr(selection, "SMALL_SELECTION_MAX_SONGS", 0)
    if not few_playable:
        monkeypatch.setattr(selection, "SPARSE_PLAYABLE_ORDERED_MAX_SONGS", -1)
    selection._fits_id_array.cache_clear()


def _ids(pages):
    return [song_id for ids, _ in pages for song_id in ids]


def _order_statements(queries):
    return [q["sql"] for q in queries if 'FROM "grow_song_order"' in q["sql"] and "ORDER BY" in q["sql"]]


@pytest.mark.parametrize("playable", [None, "true", "false"])
@pytest.mark.parametrize("ordering", ORDERED)
def test_ordered_large_selection_reads_the_sort_key_index(songs, monkeypatch, ordering, playable):
    a, b, c, d = _ordered_setup(songs, monkeypatch)
    rebuild_song_order()
    client = APIClient()
    params = {"genre": _genre("LOCAL:reggae").pk, "subgenres": "extended", "ordering": ordering, "page_size": 1}
    if playable:
        params["playable"] = playable
    small = _ids(_walk(client, params, {}))
    anchored = {anchor: _ids(_walk(client, {**params, "from": anchor}, {})) for anchor in small}
    years = {"albumYear": [a, b, c, d], "-albumYear": [b, a, d, c]}
    if ordering in years:
        kept = {None: [a, b, c, d], "true": [a, b, c], "false": [d]}[playable]
        assert small == [song_id for song_id in years[ordering] if song_id in kept]

    _large(monkeypatch)
    with CaptureQueriesContext(connection) as queries:
        assert _ids(_walk(client, params, {})) == small
    assert _order_statements(queries)
    for anchor, expected in anchored.items():
        assert _ids(_walk(client, {**params, "from": anchor}, {})) == expected, anchor
        total = client.get(reverse("song-selection"), {**params, "from": anchor, "with_total": "true"}).json()
        assert total["overallTotal"] == len(expected)
    assert client.get(reverse("song-selection"), {**params, "with_total": "true"}).json()["overallTotal"] == len(small)


@pytest.mark.parametrize("state", ["never built", "rows not visible"])
def test_ordered_large_selection_keeps_its_queryset_until_the_index_is_ready(songs, monkeypatch, state):
    _ordered_setup(songs, monkeypatch)
    if state == "rows not visible":
        rebuild_song_order()
        SongOrder.objects.all().delete()
    _large(monkeypatch)
    params = {"genre": _genre("LOCAL:reggae").pk, "subgenres": "extended", "ordering": "title"}
    with CaptureQueriesContext(connection) as queries:
        response = APIClient().get(reverse("song-selection"), params)
    assert len(response.json()["results"]) == 4
    assert not _order_statements(queries)


@pytest.mark.parametrize("playable", ["true", "false"])
def test_ordered_large_selection_does_not_walk_the_index_for_few_playable_songs(songs, monkeypatch, playable):
    _ordered_setup(songs, monkeypatch)
    rebuild_song_order()
    _large(monkeypatch, few_playable=True)
    params = {"genre": _genre("LOCAL:reggae").pk, "subgenres": "extended", "ordering": "title", "playable": playable}
    with CaptureQueriesContext(connection) as queries:
        response = APIClient().get(reverse("song-selection"), params)
    assert len(response.json()["results"]) == (3 if playable == "true" else 1)
    assert bool(_order_statements(queries)) == (playable == "false")


@pytest.mark.parametrize("ordering", ORDERED)
def test_ordered_page_walks_the_index_without_sorting_the_catalogue(songs, monkeypatch, ordering):
    _ordered_setup(songs, monkeypatch)
    rebuild_song_order()
    _large(monkeypatch)
    params = {"genre": _genre("LOCAL:reggae").pk, "subgenres": "extended", "ordering": ordering, "playable": "true"}
    with CaptureQueriesContext(connection) as queries:
        APIClient().get(reverse("song-selection"), params)
    with transaction.atomic(), connection.cursor() as cursor:
        for setting in ("enable_seqscan", "enable_bitmapscan", "enable_sort"):
            cursor.execute(f"SET LOCAL {setting} = off")
        cursor.execute(f"EXPLAIN {_order_statements(queries)[0]}")
        plan = "\n".join(row[0] for row in cursor.fetchall())
    index = "title" if ordering.endswith("title") else "year"
    assert f"using grow_song_order_{index}_idx" in plan
