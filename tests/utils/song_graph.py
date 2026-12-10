from collections import defaultdict
from contextlib import contextmanager

from django.db import connection, transaction
from the_music_tree_genre_kit.genre_graph.models import GenreGraphAssignmentState, GenreGraphDataset
from the_music_tree_genre_kit.genre_graph.storage import replace_graph, replace_track_attributions

from grow.genre_graph.closure_projection import project_genre_closures
from grow.genre_graph.parents import project_classification_parents
from grow.genre_graph.service import DATASET_KEY, set_song_genre, song_genre
from grow.genre_graph.tmt_ids import mint_tmt_id
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.song.Song import Song

TEST_REGION = "Test region"


@contextmanager
def reject_scalar_genre_projection():
    if connection.vendor != "postgresql":
        yield
        return
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('grow_effective_genre(uuid)'::regprocedure)")
        original_function = cursor.fetchone()[0]
        cursor.execute(
            """CREATE OR REPLACE FUNCTION grow_effective_genre(p_track uuid) RETURNS uuid LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'Unexpected scalar genre projection'; END $$"""
        )
        yield
        cursor.execute(original_function)


def install_song_graph(assignments, *, classifications=(), node_overrides=None, relations=(), regional=None):
    """Install explicit test semantics independently of Song.genre and display parents.

    assignments maps each graph genre to its directly attributed songs, including
    an empty list for nodes with no direct songs. Repeated songs model polygenre.
    Every genre without a classification parent is a global root unless listed in ``regional``,
    a mapping of each regional genre to its overview: it adds a classification edge to that overview,
    which makes a node regional.
    """
    node_overrides = node_overrides or {}
    regional = regional or {}
    relations = [
        *((child, parent, "classification") for child, parent in classifications),
        *relations,
        *((genre, overview, "classification") for genre, overview in regional.items()),
    ]

    def identity(genre):
        return f"LOCAL:{genre.pk}"

    def provenance(decision):
        return {"decisionId": decision, "source": "fixture:song-graph", "rationale": "Synthetic test decision."}

    nodes = []
    for genre in assignments:
        node = {
            "id": identity(genre),
            "name": genre.name,
            "isOverview": False,
            **node_overrides.get(genre, {}),
        }
        if node["isOverview"]:
            node.update(
                overviewType="current",
                overviewProvenance=provenance(f"overview-{genre.pk}"),
                isUmbrella=True,
            )
        nodes.append(node)
    non_roots = {child for child, _, kind in relations if kind == "classification"}
    roots = [
        genre
        for genre, node in zip(assignments, nodes, strict=True)
        if genre not in non_roots and not node["isOverview"]
    ]
    payload = {
        "contractVersion": 7,
        "curationExportedOn": "2026-11-14T00:00:00Z",
        "nodes": nodes,
        "relations": [
            {
                "childId": identity(child),
                "parentId": identity(parent),
                "type": relation_type,
                "provenance": provenance(f"{relation_type}-{identity(child)}-{identity(parent)}"),
            }
            for child, parent, relation_type in relations
        ],
        "globalRoots": [
            {"nodeId": identity(genre), "provenance": provenance(f"global-root-{genre.pk}")} for genre in roots
        ],
    }
    current = GenreGraphDataset.objects.filter(pk=DATASET_KEY).first()
    dataset = replace_graph(key=DATASET_KEY, payload=payload, expected_revision=current.revision if current else None)
    songs = defaultdict(dict)
    for genre, attributed in assignments.items():
        node = dataset.nodes.get(identity=identity(genre))
        Genre.objects.filter(pk=genre.pk).update(graph_node=node, genre_graph_id=node.identity)
        # Binding mints the stable id once; a re-install keeps the id the genre already holds.
        Genre.objects.filter(pk=genre.pk, tmt_id__isnull=True).update(tmt_id=mint_tmt_id(node.identity))
        for song in attributed:
            songs[song.pk][node.identity] = [provenance(f"song-{song.pk}-{node.identity}")]
    project_classification_parents(payload)
    project_genre_closures(DATASET_KEY)
    for song_id, attributions in songs.items():
        replace_track_attributions(
            key=DATASET_KEY,
            track_id=song_id,
            attributions=attributions,
            expected_revision=dataset.revision,
            expected_assignment_revision=GenreGraphAssignmentState.objects.filter(dataset=dataset, track_id=song_id)
            .values_list("revision", flat=True)
            .first(),
        )
    return dataset


_EXTRA_PARENTS: dict[int, dict[int, None]] = {}


def link_extra_parents(child, *parents):
    """Declare graph parents of ``child`` beyond its display ``parent``; every install until the test ends publishes them."""
    _EXTRA_PARENTS.setdefault(child.pk, {}).update(dict.fromkeys(parent.pk for parent in parents))


def unlink_extra_parent(child, parent):
    _EXTRA_PARENTS.get(child.pk, {}).pop(parent.pk, None)


def reset_extra_parents():
    _EXTRA_PARENTS.clear()


# Songs created with their genre by ModelFixtureFactory.create_song: the legacy Track.genre column is no longer written.
_SONG_GENRES: list[tuple[Song, Genre]] = []


def record_song_genre(song: Song, genre: Genre | None) -> None:
    if genre is not None:
        _SONG_GENRES.append((song, genre))


def reset_song_genres() -> None:
    _SONG_GENRES.clear()


def move_song_genre(song: Song, genre: Genre | None, *, actor=None) -> None:
    """Move a song to ``genre`` through its grow attribution, then run the side effects of a genre change."""
    if genre is not None:
        genre.refresh_from_db()  # install_graph_from_parents() may have written its graph_node since it was loaded.
    old_genre = song_genre(song)
    set_song_genre(
        song, genre, provenance={"decisionId": "test-song-genre", "source": "test", "rationale": "Synthetic."}
    )
    Song.objects.record_semantic_genre_change(song, old_genre=old_genre, actor=actor)


def install_graph_from_parents():
    """Publish a graph mirroring the genres' ``parent``, the ``link_extra_parents`` edges and the recorded song genres.

    A regional genre with no regional parent joins one extra overview (canonical, so it appears in trees),
    so its links to canonical genres are expression edges, as in the real graph.
    """
    overview = Genre.objects.filter(user__isnull=True, name=TEST_REGION).first()
    genres = list(Genre.objects.filter(user__isnull=True).exclude(name=TEST_REGION))
    by_pk = {genre.pk: genre for genre in genres}
    regional_pks = {genre.pk for genre in genres if genre.tree_name != "global"}
    classifications, tops = [], []
    for genre in genres:
        parent_pks = [
            *([genre.parent_id] if genre.parent_id else []),
            *_EXTRA_PARENTS.get(genre.pk, ()),
        ]
        parents = [by_pk[pk] for pk in dict.fromkeys(parent_pks) if pk in by_pk]
        classifications.extend((genre, parent) for parent in parents)
        if genre.pk in regional_pks and not any(parent.pk in regional_pks for parent in parents):
            tops.append(genre)
    assignments = {genre: [] for genre in genres}
    for song, genre in _SONG_GENRES:
        if genre.pk in by_pk:
            assignments[by_pk[genre.pk]].append(song)
    overrides, regional = {}, {}
    if tops:
        overview = overview or Genre.objects.create(name=TEST_REGION, user=None, tree_name="regional")
        assignments[overview] = []
        overrides[overview] = {"isOverview": True}
        regional = dict.fromkeys(tops, overview)
    dataset = install_song_graph(
        assignments, classifications=classifications, node_overrides=overrides, regional=regional
    )
    # install_song_graph writes attributions only; the genre playlist rels come from the song side, as in the song import merge.
    for song, _genre in _SONG_GENRES:
        Song.objects.sync_genre_playlists(song)
    return dataset
