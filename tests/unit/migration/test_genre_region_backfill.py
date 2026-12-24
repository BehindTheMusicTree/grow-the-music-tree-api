from importlib import import_module
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from the_music_tree_genre_kit.genre_graph.models import GenreGraphDataset, GenreGraphRevision
from the_music_tree_genre_kit.genre_graph.storage import current_payload

from grow.genre_graph.models import GenreRegion
from tests.utils.historical_owner_columns import restore_owner_columns
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import install_graph_from_parents

migration = import_module("grow.migrations.0227_genre_locations")


def run_backfill():
    apps = MigrationLoader(connection).project_state(("grow", "0227_genre_locations")).apps
    migration.backfill(apps, SimpleNamespace(connection=connection))


def rows():
    return set(GenreRegion.objects.values_list("genre_id", "region_id", "is_inherited"))


def publish_regional_genres():
    restore_owner_columns()
    factory = ModelFixtureFactory(default_user=None)
    parent = factory.create_genre("Parent", tree_name="regional")
    factory.create_genre("Child", parent=parent, tree_name="regional")
    return install_graph_from_parents()


@pytest.mark.django_db
def test_backfill_projects_the_published_payload_like_publication():
    publish_regional_genres()
    published = rows()
    assert {is_inherited for _genre, _region, is_inherited in published} == {True, False}

    GenreRegion.objects.all().delete()
    run_backfill()

    assert rows() == published


@pytest.mark.django_db
def test_backfill_writes_nothing_without_a_dataset():
    restore_owner_columns()
    run_backfill()
    assert not rows()


@pytest.mark.django_db
def test_backfill_writes_nothing_for_an_older_contract():
    dataset = publish_regional_genres()
    GenreRegion.objects.all().delete()
    revision = uuid4()
    payload = {**current_payload(dataset), "contractVersion": 8}
    GenreGraphRevision.objects.create(dataset=dataset, revision=revision, payload=payload)
    GenreGraphDataset.objects.filter(pk=dataset.pk).update(contract_version=8, revision=revision)
    run_backfill()
    assert not rows()
