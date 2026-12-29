"""`0245_clear_genre_display_projection`."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.children.tag.Tag import Tag
from tests.utils.ModelFixtureFactory import ModelFixtureFactory

pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def _migrate(target: str) -> None:
    MigrationExecutor(connection).migrate([("grow", target)])


def _row_versions() -> list[tuple]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT uuid, xmin::text FROM grow_criteria ORDER BY uuid")
        return cursor.fetchall()


def test_genres_cleared_tags_kept_and_second_run_writes_nothing():
    _migrate("0244_song_origins_combined_genre_targets_lists")
    factory = ModelFixtureFactory(default_user=None)
    top, child = factory.create_genre("Top"), factory.create_genre("Child")
    tag_parent = factory.create_tag("Mood")
    tag = factory.create_tag("Calm", parent=tag_parent)
    Genre.objects.filter(pk=child.pk).update(parent=top, root=top)

    _migrate("0245_clear_genre_display_projection")

    assert list(Genre.objects.filter(pk=child.pk).values_list("parent_id", "root_id")) == [(None, child.pk)]
    assert list(Tag.objects.filter(pk=tag.pk).values_list("parent_id", "root_id")) == [(tag_parent.pk, tag_parent.pk)]
    versions = _row_versions()

    _migrate("0244_song_origins_combined_genre_targets_lists")
    _migrate("0245_clear_genre_display_projection")

    assert _row_versions() == versions
