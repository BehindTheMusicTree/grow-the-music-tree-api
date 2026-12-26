"""The guard of `0234_retire_playlists`: it drops nothing unless the view weights equal the oracle."""

import uuid

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from tests.utils.pre_retirement_db import LAST_REVERSIBLE

pytestmark = pytest.mark.usefixtures("pre_retirement_db")

RETIREMENT = [("grow", "0234_retire_playlists")]

# Frozen: the closure projection as it was while each row also pointed at the ancestor's playlist.
PROJECT_SQL = """
    INSERT INTO grow_genre_closure (playlist_id, ancestor_id, scope, descendant_id)
    SELECT cp.playlist_id, ac.uuid, a.scope, dc.uuid
    FROM the_music_tree_genre_kit_genregraphaccess a
    JOIN grow_criteria ac ON ac.graph_node_id = a.ancestor_id
    JOIN grow_criteria_playlist cp ON cp.criteria_id = ac.uuid
    JOIN grow_criteria dc ON dc.graph_node_id = a.descendant_id
"""
CLASSIFICATION_SQL = """
    INSERT INTO grow_genre_closure (playlist_id, ancestor_id, scope, descendant_id)
    SELECT cp.playlist_id, c.uuid, 'classification', c.uuid
    FROM grow_criteria c JOIN grow_criteria_playlist cp ON cp.criteria_id = c.uuid
    WHERE c.graph_node_id IS NOT NULL
"""
CLOSURE = "SELECT ancestor_id, scope, descendant_id FROM grow_genre_closure ORDER BY 1, 2, 3"


def apps_at_retirement_base():
    loader = MigrationExecutor(connection).loader
    leaves = [n for n in loader.graph.leaf_nodes() if n[0] not in ("grow", "the_music_tree_genre_kit")]
    targets = [*leaves, *LAST_REVERSIBLE, ("the_music_tree_genre_kit", "0034_remove_track_genre")]
    return loader.project_state(targets).apps


def fetch(sql):
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchall()


def execute(sql, params=None):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)


class Catalogue:
    """A parent genre and its child, with one playable song each and an unplayable song under the child."""

    def __init__(self):
        self.apps = apps_at_retirement_base()
        self.model = self.apps.get_model
        dataset, _ = self.model("the_music_tree_genre_kit", "GenreGraphDataset").objects.get_or_create(
            key="grow", defaults={"contract_version": 1, "curation_exported_on": "2026-01-01T00:00:00Z"}
        )
        self.dataset = dataset
        self.parent, parent_node = self.genre("Parent")
        self.child, child_node = self.genre("Child")
        Access = self.model("the_music_tree_genre_kit", "GenreGraphAccess")
        for ancestor, descendant in ((parent_node, parent_node), (child_node, child_node), (parent_node, child_node)):
            Access.objects.create(dataset=dataset, scope="extended", ancestor=ancestor, descendant=descendant)
        self.playlists = {genre.pk: self.playlist(genre) for genre in (self.parent, self.child)}
        execute(PROJECT_SQL)
        execute(CLASSIFICATION_SQL)
        self.parent_song = self.song("parentsong1", self.parent, 5)
        self.child_song = self.song("childsong01", self.child, 10)
        self.unplayable_song = self.song("unplayable1", self.child, 100, reason="unavailable")

    def genre(self, name):
        node = self.model("the_music_tree_genre_kit", "GenreGraphNode").objects.create(
            dataset=self.dataset, identity=f"LOCAL:{name}", state="active", is_umbrella=False, is_overview=False
        )
        pk = uuid.uuid4()
        genre = self.model("grow", "Genre").objects.create(
            uuid=pk,
            _name=name,
            root_id=pk,
            type_id=0,
            tree_name="global",
            graph_node=node,
            genre_graph_id=node.identity,
        )
        return genre, node

    def playlist(self, genre):
        return self.model("grow", "CriteriaPlaylist").objects.create(criteria_id=genre.pk, type_id=0)

    def song(self, video_id, genre, views, reason=None):
        song = self.model("grow", "Song").objects.create(
            title=video_id,
            youtube_video_id=video_id,
            youtube_view_count=views,
            youtube_unplayable_reason=reason,
        )
        # `grow_song.genre_id` is derived by trigger from the attribution.
        self.model("the_music_tree_genre_kit", "GenreGraphAttribution").objects.create(
            dataset=self.dataset, node_id=genre.graph_node_id, track_id=song.track_id
        )
        return song

    def link(self, genre, *songs):
        Rel = self.model("the_music_tree_genre_kit", "TrackPlaylistRel")
        for position, song in enumerate(songs, start=1):
            Rel.objects.create(
                playlist_id=self.playlists[genre.pk].playlist_id, track_id=song.track_id, position=position
            )


@pytest.fixture
def catalogue():
    return Catalogue()


@pytest.fixture
def linked_catalogue(catalogue):
    catalogue.link(catalogue.parent, catalogue.parent_song, catalogue.child_song)
    catalogue.link(catalogue.child, catalogue.child_song)
    return catalogue


def retire():
    MigrationExecutor(connection).migrate(RETIREMENT)


def test_stale_and_missing_links_explain_a_divergence_and_the_migration_passes(catalogue, caplog):
    catalogue.link(catalogue.parent, catalogue.child_song, catalogue.unplayable_song)
    catalogue.link(catalogue.child, catalogue.child_song)
    closure = fetch(CLOSURE)

    retire()

    assert "1 historical counters explained" in caplog.text
    assert fetch("SELECT to_regclass('grow_criteria_playlist')") == [(None,)]
    assert fetch(CLOSURE) == closure
    assert closure


@pytest.mark.parametrize(
    ("corruption", "anomaly"),
    [
        ("UPDATE grow_genre_view_weight SET views_count = views_count + 1", "new weight differs from the oracle"),
        ("UPDATE grow_criteria_playlist SET views_count = views_count + 1", "stored counter differs from its links"),
    ],
)
def test_wrong_weight_or_counter_aborts_and_drops_nothing(linked_catalogue, corruption, anomaly):
    execute(corruption)

    with pytest.raises(RuntimeError, match=anomaly):
        retire()

    assert_nothing_dropped()


def test_genre_without_playlist_aborts_and_drops_nothing(linked_catalogue):
    linked_catalogue.genre("Unlisted")

    with pytest.raises(RuntimeError, match="genre without a playlist"):
        retire()

    assert_nothing_dropped()


def assert_nothing_dropped():
    assert fetch("SELECT count(*) FROM grow_criteria_playlist WHERE criteria_id IS NOT NULL") == [(2,)]
    assert fetch("SELECT count(*) FROM the_music_tree_genre_kit_track_playlist_rel") == [(3,)]
    assert ("grow", "0234_retire_playlists") not in MigrationExecutor(connection).loader.applied_migrations


def test_only_playlist_plays_are_deleted(linked_catalogue):
    ContentType = linked_catalogue.model("contenttypes", "ContentType")
    Play = linked_catalogue.model("grow", "Play")
    kept = ("grow", "song")
    for app_label, model in (
        ("grow", "criteriaplaylist"),
        ("grow", "genreplaylist"),
        ("grow", "tagplaylist"),
        ("grow", "manualplaylist"),
        ("the_music_tree_genre_kit", "playlist"),
        kept,
    ):
        content_type, _ = ContentType.objects.get_or_create(app_label=app_label, model=model)
        Play.objects.create(content_type_id=content_type.pk, content_uuid=uuid.uuid4())

    retire()

    assert fetch(
        "SELECT c.app_label, c.model FROM grow_play p JOIN django_content_type c ON c.id = p.content_type_id"
    ) == [kept]
