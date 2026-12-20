from django.contrib.auth.models import User
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from grow.model.artist.Artist import Artist
from grow.model.criteria.Criteria import Criteria
from tests.utils.AppTestCase import AppTestCase

BEFORE = "0213_import_actor_expand"

TABLES = (
    "grow_album",
    "grow_artist",
    "grow_criteria",
    "grow_curation_entry",
    "grow_genre_edge_rule",
    "grow_history_entry",
    "grow_play",
    "the_music_tree_genre_kit_track",
    "the_music_tree_genre_kit_playlist",
    "the_music_tree_genre_kit_track_playlist_rel",
)
CONSTRAINTS = {f"{table}_no_catalogue_owner": True for table in TABLES}


def _constraints() -> dict[str, bool]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT conname, convalidated FROM pg_constraint WHERE conname LIKE '%%_no_catalogue_owner'")
        return dict(cursor.fetchall())


def _leaf_nodes():
    executor = MigrationExecutor(connection)
    return executor, executor.loader.graph.leaf_nodes()


class CatalogueOwnerConstraintTestCase(AppTestCase):
    def test_all_ten_constraints_are_validated_at_head(self):
        assert _constraints() == CONSTRAINTS

    def test_refuses_an_owner_on_a_catalogue_artist(self):
        artist = self.model_fixture_factory.create_artist(name="Unowned")
        owner = User.objects.create_user(username="owner")
        with self.assertRaises(IntegrityError) as raised, transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {Artist._meta.db_table} SET user_id = %s WHERE {Artist._meta.pk.column} = %s",
                [owner.pk, artist.pk],
            )
        assert "grow_artist_no_catalogue_owner" in str(raised.exception)

    def test_refuses_an_owner_on_a_catalogue_criteria(self):
        genre = self.model_fixture_factory.create_genre(name="Unowned")
        owner = User.objects.create_user(username="owner")
        with self.assertRaises(IntegrityError) as raised, transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {Criteria._meta.db_table} SET user_id = %s WHERE {Criteria._meta.pk.column} = %s",
                [owner.pk, genre.pk],
            )
        assert "grow_criteria_no_catalogue_owner" in str(raised.exception)


class CatalogueOwnerMigrationTestCase(TransactionTestCase):
    def tearDown(self):
        # The flush that follows only knows the current models: leave the schema at the leaf migration.
        executor, leaves = _leaf_nodes()
        executor.migrate(leaves)
        super().tearDown()

    def test_reverse_drops_the_constraints_and_forward_validates_them_again(self):
        executor = MigrationExecutor(connection)
        executor.migrate([("grow", BEFORE)])
        assert _constraints() == {}

        executor, leaves = _leaf_nodes()
        executor.migrate(leaves)
        assert _constraints() == CONSTRAINTS
