from importlib import import_module

from grow.model.criteria.children.genre.Genre import Genre
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from tests.utils.AppTestCase import AppTestCase
from tests.utils.historical_apps import historical_apps

migration_module = import_module("grow.migrations.0036_locked_genres_to_curation_entries")
REASON = "migrated grow admin lock"
LEGACY_EDGE_LISTS = {"canonical_parent", "accepted_canonical_roots"}


from tests.utils.historical_owner_columns import restore_owner_columns


class TestCase(AppTestCase):
    def setUp(self):
        restore_owner_columns()
        super().setUp()
        self.apps = historical_apps(("grow", "0036_locked_genres_to_curation_entries"))
        self.rock = self.model_fixture_factory.create_genre("Rock", wikidata_id="Q8880001")
        self._as_canonical(self.rock)

    def _locked(self, name: str, wikidata_id: str | None, *actions: HistoryAction, **kwargs) -> Genre:
        genre = self.model_fixture_factory.create_genre(
            name, wikidata_id=wikidata_id, is_manually_edited=True, **kwargs
        )
        for action in actions:
            HistoryEntry.objects.record(genre, action=action, actor=self.admin)
        self._as_canonical(genre)
        return genre

    @staticmethod
    def _as_canonical(genre: Genre) -> None:
        """At migration 0036 the global tree was still named `canonical`; regional genres keep their name."""
        if genre.tree_name == "global":
            Genre.objects.filter(pk=genre.pk).update(tree_name="canonical")

    def _migrate(self) -> None:
        migration_module.locked_genres_to_curation_entries(self.apps, None)

    def _rows(self, list_name: str) -> list[dict]:
        entries = CurationEntry.objects.filter(list_name=list_name, key__startswith="Q888")
        if list_name in LEGACY_EDGE_LISTS:  # no longer in the lists registry: the migration still writes raw entries
            return [{"item_id": e.key, **e.values, **({"reason": e.reason} if e.reason else {})} for e in entries]
        return [e.row for e in entries]

    def test_history_trail_then_matching_rules(self):
        self._locked("Punk rock", "Q8880002", HistoryAction.RENAMED, HistoryAction.PARENT_CHANGED, parent=self.rock)
        self._locked("Pala", "Q8880003", HistoryAction.ROOT_ACCEPTED)
        excluded = self._locked("Nenia", "Q8880004", HistoryAction.EXCLUDED, is_excluded=True)

        self._migrate()

        assert self._rows("label_overrides") == [
            {"item_id": "Q8880002", "display_label": "Punk rock", "reason": REASON}
        ]
        assert self._rows("canonical_parent") == [
            {
                "item_id": "Q8880002",
                "reason": REASON,
                "parent_item_id": "Q8880001",
                "exclude_other_parents": True,
            }
        ]
        assert self._rows("accepted_canonical_roots") == [{"item_id": "Q8880003"}]
        assert self._rows("out_of_scope_genres") == [{"item_id": "Q8880004", "reason": REASON}]
        assert Genre.objects.get(pk=excluded.pk).is_manually_edited

    def test_inexpressible_or_pipeline_only_edits_then_no_rule(self):
        self._locked("Local", None, HistoryAction.RENAMED)
        self._locked("Root now", "Q8880005", HistoryAction.PARENT_CHANGED)
        self._locked("Regional", "Q8880006", HistoryAction.PARENT_CHANGED, tree_name="regional", parent=self.rock)
        pipeline_renamed = self.model_fixture_factory.create_genre("Piped", wikidata_id="Q8880007")
        HistoryEntry.objects.record(pipeline_renamed, action=HistoryAction.RENAMED, actor=None)

        self._migrate()

        assert not CurationEntry.objects.filter(key__startswith="Q888").exists()

    def test_synthetic_local_genre_then_no_rule(self):
        self._locked("Dub grouping", "LOCAL:dub-888", HistoryAction.RENAMED)

        self._migrate()

        assert not CurationEntry.objects.filter(key="LOCAL:dub-888").exists()

    def test_excluded_genre_then_no_parent_rule_through_it(self):
        excluded_parent = self._locked("Nenia", "Q8880004", HistoryAction.EXCLUDED, is_excluded=True)
        self._locked("Child", "Q8880008", HistoryAction.PARENT_CHANGED, parent=excluded_parent)
        self._locked("Both", "Q8880009", HistoryAction.PARENT_CHANGED, HistoryAction.EXCLUDED, is_excluded=True)

        self._migrate()

        assert self._rows("canonical_parent") == []
        assert {r["item_id"] for r in self._rows("out_of_scope_genres")} == {"Q8880004", "Q8880009"}

    def test_excluded_genre_referenced_by_parent_rule_then_no_exclusion_rule(self):
        CurationEntry.objects.bulk_create(
            [
                CurationEntry(
                    list_name="canonical_parent",
                    key="Q8880010",
                    values={"parent_item_id": "Q8880004", "exclude_other_parents": False},
                    reason="x",
                )
            ]
        )
        self._locked("Nenia", "Q8880004", HistoryAction.EXCLUDED, is_excluded=True)

        self._migrate()

        assert self._rows("out_of_scope_genres") == []

    def test_already_in_an_exclusive_list_then_left_alone(self):
        CurationEntry.objects.upsert("theme_genres", {"item_id": "Q8880004", "reason": "x"})
        self._locked("Nenia", "Q8880004", HistoryAction.EXCLUDED, is_excluded=True)

        self._migrate()

        assert self._rows("out_of_scope_genres") == []

    def test_rerun_then_idempotent(self):
        self._locked("Punk rock", "Q8880002", HistoryAction.RENAMED)
        self._migrate()
        before = list(CurationEntry.objects.filter(key__startswith="Q888").values("uuid", "values", "updated_on"))

        self._migrate()

        assert (
            list(CurationEntry.objects.filter(key__startswith="Q888").values("uuid", "values", "updated_on")) == before
        )
