import pytest
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException

from grow.genre_graph.models import GenreClassificationParent
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_graph_from_parents


class TestCase(AppTestCase):
    def test_assert_required_roots_present_raises_when_absent(self):
        self.model_fixture_factory.create_genre("Electronic")

        with pytest.raises(AppValidationException):
            Genre.objects.assert_required_roots_present()

    def test_assert_required_roots_present_does_not_raise_when_present(self):
        self.model_fixture_factory.create_genre("Mainstream Pop")
        install_graph_from_parents()

        Genre.objects.assert_required_roots_present()

    def test_assert_required_roots_present_requires_root_placement(self):
        root = self.model_fixture_factory.create_genre("Electronic")
        self.model_fixture_factory.create_genre("Mainstream Pop", parent=root)
        install_graph_from_parents()

        with pytest.raises(AppValidationException):
            Genre.objects.assert_required_roots_present()

    def test_delete_instance_on_sole_required_root_raises_and_rolls_back(self):
        root = self.model_fixture_factory.create_genre("Mainstream Pop")
        install_graph_from_parents()
        root_pk = root.pk

        with pytest.raises(AppValidationException):
            Genre.objects.delete_instance(root)

        assert Genre.objects.filter(pk=root_pk).exists()

    def test_delete_instance_on_unrelated_genre_succeeds_when_required_root_already_missing(self):
        electronic = self.model_fixture_factory.create_genre("Electronic")

        Genre.objects.delete_instance(electronic)

        assert not Genre.objects.filter(pk=electronic.pk).exists()

    def test_update_instance_renaming_required_root_away_raises_and_rolls_back(self):
        root = self.model_fixture_factory.create_genre("Mainstream Pop")
        install_graph_from_parents()

        with pytest.raises(AppValidationException):
            Genre.objects.update_instance(root, name="Pop 2.0")

        root.refresh_from_db()
        assert root.name == "Mainstream Pop"

    def test_update_instance_reparenting_required_root_raises_and_rolls_back(self):
        other = self.model_fixture_factory.create_genre("Electronic", wikidata_id="Q9778")
        root = self.model_fixture_factory.create_genre("Mainstream Pop")
        install_graph_from_parents()

        with pytest.raises(AppValidationException):
            Genre.objects.update_instance(root, parent=other, actor=self.admin)

        assert not GenreClassificationParent.objects.filter(child_id=root.pk).exists()

    def test_update_instance_on_required_root_unrelated_field_succeeds(self):
        root = self.model_fixture_factory.create_genre("Mainstream Pop")
        install_graph_from_parents()

        updated = Genre.objects.update_instance(root, summary="A short blurb.")

        assert updated.summary == "A short blurb."

    def test_update_summary_clears_summary_source_url(self):
        root = self.model_fixture_factory.create_genre(
            "Mainstream Pop", summary_source_url="https://en.wikipedia.org/wiki/Pop"
        )

        updated = Genre.objects.update_instance(root, summary="Mine.")

        updated.refresh_from_db()
        assert updated.summary_source_url is None

    def test_update_other_fields_keeps_summary_source_url(self):
        root = self.model_fixture_factory.create_genre(
            "Mainstream Pop", summary="Wiki text.", summary_source_url="https://en.wikipedia.org/wiki/Pop"
        )

        updated = Genre.objects.update_instance(root, summary="Wiki text.")

        updated.refresh_from_db()
        assert updated.summary_source_url == "https://en.wikipedia.org/wiki/Pop"

    def test_create_without_actor_does_not_lock_and_logs_pipeline_history(self):
        genre = self.model_fixture_factory.create_genre("Electronic")

        assert genre.is_manually_edited is False
        entry = HistoryEntry.objects.get(content_uuid=genre.uuid, action=HistoryAction.CREATED)
        assert entry.actor is None

    def test_create_with_actor_locks_and_logs_admin_history(self):
        parent = self.model_fixture_factory.create_genre("Music", wikidata_id="Q1")

        genre = self.model_fixture_factory.create_genre("Electronic", actor=self.admin, parent=parent)

        assert genre.is_manually_edited is True
        entry = HistoryEntry.objects.get(content_uuid=genre.uuid, action=HistoryAction.CREATED)
        assert entry.actor == self.admin

    def test_update_instance_parent_change_by_admin_locks_and_logs(self):
        root = self.model_fixture_factory.create_genre("Rock", wikidata_id="Q11399")
        genre = self.model_fixture_factory.create_genre("Electronic", wikidata_id="Q9778")
        install_graph_from_parents()

        Genre.objects.update_instance(genre, parent=root, actor=self.admin)

        genre.refresh_from_db()
        assert genre.is_manually_edited is True
        entry = HistoryEntry.objects.get(content_uuid=genre.uuid, action=HistoryAction.PARENT_CHANGED)
        assert entry.actor == self.admin
        assert entry.old_value is None
        assert entry.new_value == "Rock"

    def test_update_instance_rename_by_admin_locks_and_logs(self):
        genre = self.model_fixture_factory.create_genre("Electronic")

        Genre.objects.update_instance(genre, name="Electronica", actor=self.admin)

        genre.refresh_from_db()
        assert genre.is_manually_edited is True
        entry = HistoryEntry.objects.get(content_uuid=genre.uuid, action=HistoryAction.RENAMED)
        assert entry.old_value == "Electronic"
        assert entry.new_value == "Electronica"

    def test_delete_instance_logs_history_before_deletion(self):
        genre = self.model_fixture_factory.create_genre("Electronic")
        genre_uuid = genre.uuid

        Genre.objects.delete_instance(genre, actor=self.admin)

        entry = HistoryEntry.objects.get(content_uuid=genre_uuid, action=HistoryAction.DELETED)
        assert entry.old_value == "Electronic"
        assert entry.actor == self.admin

    def test_exclude_instance_sets_flag_and_logs_history(self):
        genre = self.model_fixture_factory.create_genre("Electronic")

        excluded = Genre.objects.exclude_instance(genre, "theme", actor=self.admin)

        assert excluded.is_excluded is True
        entry = HistoryEntry.objects.get(content_uuid=genre.uuid, action=HistoryAction.EXCLUDED)
        assert entry.actor == self.admin

    def test_exclude_instance_referenced_by_a_curation_rule_raises_and_rolls_back(self):
        genre = self.model_fixture_factory.create_genre("Electronic", wikidata_id="Q999991001")
        CurationEntry.objects.upsert("summary_overrides", {"item_id": "Q999991001", "summary": "s", "reason": "r"})

        with pytest.raises(AppValidationException):
            Genre.objects.exclude_instance(genre, "theme", actor=self.admin)

        genre.refresh_from_db()
        assert genre.is_excluded is False

    def test_exclude_instance_on_sole_required_root_raises_and_rolls_back(self):
        root = self.model_fixture_factory.create_genre("Mainstream Pop")
        install_graph_from_parents()

        with pytest.raises(AppValidationException):
            Genre.objects.exclude_instance(root, "theme", actor=self.admin)

        root.refresh_from_db()
        assert root.is_excluded is False
