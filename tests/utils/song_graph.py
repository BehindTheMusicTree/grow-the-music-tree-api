from collections import defaultdict
from contextlib import contextmanager

from django.db import connection, transaction
from the_music_tree_genre_graph import with_derived_umbrellas
from the_music_tree_genre_kit.genre_graph.models import GenreGraphAssignmentState, GenreGraphDataset

from grow.genre_graph.service import (
    DATASET_KEY,
    import_reference_graph,
    set_song_genre,
    song_genre,
    write_song_attributions,
)
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.song.Song import Song
from tests.utils.curation_export import record_graph_export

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


def install_song_graph(
    assignments, *, classifications=(), node_overrides=None, relations=(), regional=None, identities=None
):
    """Publish explicit test semantics through the real reference graph import.

    assignments maps each graph genre to its directly attributed songs, including
    an empty list for nodes with no direct songs. Repeated songs model polygenre.
    Every genre without a classification parent is a global root unless listed in ``regional``,
    a mapping of each regional genre to its overview: it adds a classification edge to that overview,
    which makes a node regional. A genre's ``parent`` is its display parent when the edge to it is declared,
    so the import keeps the display tree the test built.
    """
    node_overrides = node_overrides or {}
    regional = regional or {}
    relations = [
        *((child, parent, "classification") for child, parent in classifications),
        *relations,
        *((genre, overview, "classification") for genre, overview in regional.items()),
    ]

    def identity(genre):
        return (identities or {}).get(genre, genre.wikidata_id or f"LOCAL:{genre.pk}")

    def provenance(decision):
        return {"decisionId": decision, "source": "fixture:song-graph", "rationale": "Synthetic test decision."}

    # Compared by primary key: ``genre.parent`` is a Criteria, which never equals a Genre instance.
    declared = {(child.pk, parent.pk) for child, parent, kind in relations if kind in {"classification", "succession"}}
    classified_parents = {parent.pk for _child, parent, kind in relations if kind == "classification"}
    assigned = {genre.pk: identity(genre) for genre in assignments}
    nodes = []
    for genre in assignments:
        node = {
            "id": identity(genre),
            "name": genre.name,
            "isOverview": False,
            **node_overrides.get(genre, {}),
        }
        if genre.is_umbrella and genre.pk in classified_parents:
            node["isUmbrella"] = True
        if genre.parent_id in assigned and (genre.pk, genre.parent_id) in declared:
            node["displayParentId"] = assigned[genre.parent_id]
        nodes.append(node)
    non_roots = {child for child, _, kind in relations if kind == "classification"}
    roots = [
        genre
        for genre, node in zip(assignments, nodes, strict=True)
        if genre not in non_roots and not node["isOverview"]
    ]
    payload = {
        "contractVersion": 9,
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
    payload = with_derived_umbrellas(payload)
    listed = {node["id"] for node in nodes}
    active = current.nodes.filter(is_active=True).values_list("identity", flat=True) if current else []
    retirements = {
        node_id: {"target": None, "provenance": provenance(f"retire-{node_id}")}
        for node_id in active
        if node_id not in listed
    }
    record_graph_export(payload)
    dataset = import_reference_graph(
        payload=payload,
        mapping={identity(genre): str(genre.pk) for genre in assignments},
        expected_revision=current.revision if current else None,
        curation_exported_on=payload["curationExportedOn"],
        retirements=retirements,
    )
    songs = defaultdict(dict)
    for genre, attributed in assignments.items():
        for song in attributed:
            songs[song.pk][identity(genre)] = [provenance(f"song-{song.pk}-{identity(genre)}")]
    for song_id, attributions in songs.items():
        state = GenreGraphAssignmentState.objects.filter(dataset=dataset, track_id=song_id).first()
        dataset = write_song_attributions(
            song_id=song_id,
            attributions=attributions,
            expected_revision=dataset.revision,
            expected_membership_revision=dataset.membership_revision,
            expected_assignment_revision=state.revision if state else None,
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
    overview = Genre.objects.filter(name=TEST_REGION).first()
    genres = list(Genre.objects.all().exclude(name=TEST_REGION))
    by_pk = {genre.pk: genre for genre in genres}
    regional_pks = {genre.pk for genre in genres if genre.tree_name != "global"}
    classifications, expressions, tops = [], [], []
    for genre in genres:
        parent_pks = [
            *([genre.parent_id] if genre.parent_id else []),
            *_EXTRA_PARENTS.get(genre.pk, ()),
        ]
        parents = [by_pk[pk] for pk in dict.fromkeys(parent_pks) if pk in by_pk]
        for parent in parents:
            if genre.pk in regional_pks and parent.pk not in regional_pks:
                expressions.append((genre, parent, "expression"))
            else:
                classifications.append((genre, parent))
        if genre.pk in regional_pks and not any(parent.pk in regional_pks for parent in parents):
            tops.append(genre)
    assignments = {genre: [] for genre in genres}
    for song, genre in _SONG_GENRES:
        if genre.pk in by_pk:
            assignments[by_pk[genre.pk]].append(song)
    overrides, regional = {}, {}
    if tops:
        overview = overview or Genre.objects.create(name=TEST_REGION, tree_name="regional")
        assignments[overview] = []
        overrides[overview] = {"isOverview": True}
        regional = dict.fromkeys(tops, overview)
    dataset = install_song_graph(
        assignments, classifications=classifications, relations=expressions, node_overrides=overrides, regional=regional
    )
    # install_song_graph writes attributions only; the genre playlist rels come from the song side, as in the song import merge.
    for song, _genre in _SONG_GENRES:
        Song.objects.sync_genre_playlists(song)
    return dataset
