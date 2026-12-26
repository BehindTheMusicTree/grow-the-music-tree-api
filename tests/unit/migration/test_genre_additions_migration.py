import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [("grow", "0174_entity_lineage_overrides_list")]
AFTER = [("grow", "0175_genre_additions")]
GLOBAL, OVERVIEW, IDENTITY = "global_parent_additions", "regional_overview_additions", "local_identities"


pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


def _identity(kind="genre", decision_id="d1", label="Label"):
    return {"kind": kind, "label": label, "decision_id": decision_id, "decision_source": "gold"}


class TestGenreAdditionsMigration(TransactionTestCase):
    def setUp(self):
        self.entries = migrate(BEFORE).get_model("grow", "CurationEntry").objects
        # Drop what earlier migrations seeded so each case controls its own lists.
        self.entries.filter(list_name__in=(GLOBAL, OVERVIEW, IDENTITY)).delete()

    def tearDown(self):
        self.entries.filter(list_name__in=(GLOBAL, OVERVIEW, IDENTITY, "global_roots")).delete()
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def _add(self, list_name, key, values):
        return self.entries.create(list_name=list_name, key=key, values=values, reason="r")

    def test_addition_with_identity_then_merged_keeping_identity_provenance(self):
        entry = self._add(GLOBAL, "LOCAL:a", {"label": "A"})
        self._add(IDENTITY, "LOCAL:a", _identity(label="A id"))
        overview = self._add(OVERVIEW, "LOCAL:o", {"label": "O"})
        self._add(IDENTITY, "LOCAL:o", _identity("overview", "d2"))

        entries = migrate(AFTER).get_model("grow", "CurationEntry").objects

        assert entries.get(pk=entry.pk).values == {
            "is_overview": False,
            "label": "A",
            "decision_id": "d1",
            "decision_source": "gold",
        }
        assert entries.get(pk=overview.pk).values["is_overview"] is True
        assert entries.get(pk=overview.pk).list_name == "genre_additions"
        assert not entries.filter(list_name=IDENTITY).exists()

    def test_addition_without_identity_then_migration_provenance(self):
        entry = self._add(GLOBAL, "LOCAL:Some Thing", {"label": "A"})

        entries = migrate(AFTER).get_model("grow", "CurationEntry").objects

        values = entries.get(pk=entry.pk).values
        assert values["decision_id"] == "migration-genre-addition-local-some-thing"
        assert values["decision_source"] == "grow curation migration"

    def test_inconsistent_data_then_refused(self):
        for case in ("orphan", "kind", "expression", "both", "duplicate", "qid"):
            with self.subTest(case=case):
                self.entries.filter(list_name__in=(GLOBAL, OVERVIEW, IDENTITY, "global_roots")).delete()
                self._seed_inconsistent(case)
                with pytest.raises(RuntimeError, match="Cannot merge the addition lists"):
                    migrate(AFTER)

    def _seed_inconsistent(self, case):
        if case == "orphan":
            self._add(IDENTITY, "LOCAL:a", _identity())
        elif case == "qid":
            self._add(GLOBAL, "Q42", {"label": "A"})
        elif case == "kind":
            self._add(GLOBAL, "LOCAL:a", {"label": "A"})
            self._add(IDENTITY, "LOCAL:a", _identity("overview"))
        elif case == "expression":
            self._add(GLOBAL, "LOCAL:a", {"label": "A"})
            self._add(IDENTITY, "LOCAL:a", _identity("expression"))
        elif case == "both":
            self._add(GLOBAL, "LOCAL:a", {"label": "A"})
            self._add(OVERVIEW, "LOCAL:a", {"label": "A"})
        else:
            self._add(GLOBAL, "LOCAL:a", {"label": "A"})
            self._add(IDENTITY, "LOCAL:a", _identity(decision_id="dup"))
            self._add("global_roots", "Q1", {"decision_id": "dup", "decision_source": "gold"})

    def test_review_items_then_moved_and_backward_splits_by_is_overview(self):
        self._add(GLOBAL, "LOCAL:a", {"label": "A"})
        self._add(OVERVIEW, "LOCAL:o", {"label": "O"})
        apps = migrate(BEFORE)
        apps.get_model("grow", "CurationReviewItem").objects.create(
            list_name=GLOBAL, key="LOCAL:a", column="item_id", item_id="LOCAL:a", reason="not_in_tree"
        )

        apps = migrate(AFTER)
        assert apps.get_model("grow", "CurationReviewItem").objects.filter(list_name="genre_additions").count() == 1
        apps = migrate(BEFORE)

        entries = apps.get_model("grow", "CurationEntry").objects
        assert entries.get(key="LOCAL:a").list_name == GLOBAL
        assert entries.get(key="LOCAL:o").list_name == OVERVIEW
        assert entries.get(key="LOCAL:o").values == {"label": "O"}
