from importlib import import_module
from types import SimpleNamespace

import pytest
from django.db import connection
from django.db.migrations.loader import MigrationLoader

from grow.genre_graph.models import GenreClassificationParent
from grow.genre_graph.parents import classification_links
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import install_song_graph

migration = import_module("grow.migrations.0178_genre_classification_parent")


from tests.utils.historical_owner_columns import restore_owner_columns


@pytest.mark.django_db
def test_backfill_projects_the_published_payload_like_publication():
    restore_owner_columns()
    factory = ModelFixtureFactory(default_user=None)
    root = factory.create_genre("Root")
    other_root = factory.create_genre("Other root")
    child = factory.create_genre("Child", parent=root)
    install_song_graph(
        {child: [], root: [], other_root: []},
        classifications=[(child, root), (child, other_root)],
        node_overrides={root: {"isOverview": True}, other_root: {"isOverview": True}},
    )
    published = set(GenreClassificationParent.objects.values_list("child_id", "parent_id"))
    assert published

    GenreClassificationParent.objects.all().delete()
    apps = MigrationLoader(connection).project_state(("grow", "0178_genre_classification_parent")).apps
    migration.backfill(apps, SimpleNamespace(connection=connection))

    assert set(GenreClassificationParent.objects.values_list("child_id", "parent_id")) == published
    assert [p["uuid"] for p in classification_links().parents[child.pk]] == [other_root.pk, root.pk]
