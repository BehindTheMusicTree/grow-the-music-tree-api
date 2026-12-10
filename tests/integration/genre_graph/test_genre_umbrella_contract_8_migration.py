import importlib
from datetime import UTC, datetime

from django.apps import apps
from the_music_tree_genre_kit.genre_graph.models import GenreGraphDataset, GenreGraphNode
from the_music_tree_genre_kit.genre_graph.storage import GRAPH_CONTRACT_VERSION

from grow.model.criteria.children.genre.Genre import Genre
from tests.utils.AppTestCase import AppTestCase
from tests.utils.ModelFixtureFactory import ModelFixtureFactory

migration = importlib.import_module("grow.migrations.0199_genre_umbrella_graph_contract_8")


class TestCase(AppTestCase):
    def _bound(self, identity: str, *, node_umbrella: bool, genre_umbrella: bool):
        node = GenreGraphNode.objects.create(
            dataset=self.dataset, identity=identity, is_umbrella=node_umbrella, is_overview=node_umbrella
        )
        genre = ModelFixtureFactory(None).create_genre(identity)
        Genre.objects.filter(pk=genre.pk).update(
            graph_node=node, genre_graph_id=node.identity, is_umbrella=genre_umbrella
        )
        return genre

    def setUp(self):
        super().setUp()
        self.dataset = GenreGraphDataset.objects.create(
            key="grow", contract_version=GRAPH_CONTRACT_VERSION, curation_exported_on=datetime(2026, 1, 1, tzinfo=UTC)
        )

    def test_childless_overview_flag_resynced_to_false(self):
        genre = self._bound("LOCAL:childless", node_umbrella=False, genre_umbrella=True)

        migration.resync_umbrellas(apps, None)

        genre.refresh_from_db()
        assert genre.is_umbrella is False

    def test_node_umbrella_resynced_to_true(self):
        genre = self._bound("LOCAL:with-members", node_umbrella=True, genre_umbrella=False)

        migration.resync_umbrellas(apps, None)

        genre.refresh_from_db()
        assert genre.is_umbrella is True

    def test_unbound_genre_keeps_its_flag(self):
        genre = ModelFixtureFactory(None).create_genre("Unbound")
        Genre.objects.filter(pk=genre.pk).update(is_umbrella=True)

        migration.resync_umbrellas(apps, None)

        genre.refresh_from_db()
        assert genre.is_umbrella is True
