from importlib import import_module
from types import SimpleNamespace

import pytest
from django.apps import apps
from django.db import connection

from grow.genre_graph.models import GenreClassificationParent
from grow.genre_graph.parents import classification_parents
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import install_graph_from_legacy_links

migration = import_module("grow.migrations.0178_genre_classification_parent")


@pytest.mark.django_db
def test_backfill_projects_the_published_payload_like_publication():
    factory = ModelFixtureFactory(default_user=None)
    root = factory.create_genre("Root")
    other_root = factory.create_genre("Other root")
    child = factory.create_genre("Child", parent=root)
    child.additional_primary_parents.add(other_root)
    install_graph_from_legacy_links()
    published = set(GenreClassificationParent.objects.values_list("child_id", "parent_id"))
    assert published

    GenreClassificationParent.objects.all().delete()
    migration.backfill(apps, SimpleNamespace(connection=connection))

    assert set(GenreClassificationParent.objects.values_list("child_id", "parent_id")) == published
    assert [p["uuid"] for p in classification_parents()[child.pk]] == [other_root.pk, root.pk]
