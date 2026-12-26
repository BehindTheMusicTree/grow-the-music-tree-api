import csv
import shutil
import tempfile
from io import StringIO
from pathlib import Path

import pytest
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse
from the_music_tree_grow_contracts.curation_lists import CURATION_LISTS, EDGE_COLUMNS

from grow.curation.rows import SEED_DIR
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from tests.utils.AppTestCase import AppTestCase


def _read_csv(list_name: str, directory=SEED_DIR) -> list[dict[str, str]]:
    with (directory / f"{list_name}.csv").open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _key(list_name: str, row: dict[str, str]) -> tuple[str, ...]:
    return tuple(row[c] for c in CURATION_LISTS[list_name].key)


def _write_header_only_lists(directory: Path) -> None:
    for list_name, spec in CURATION_LISTS.items():
        (directory / f"{list_name}.csv").write_text(",".join(spec.columns) + "\n", encoding="utf-8")
    (directory / "genre_edges.csv").write_text(",".join(EDGE_COLUMNS) + "\n", encoding="utf-8")


class TestCase(AppTestCase):
    def test_seed_csv_headers_match_registry(self):
        for list_name, curation_list in CURATION_LISTS.items():
            with (SEED_DIR / f"{list_name}.csv").open(newline="", encoding="utf-8") as f:
                assert tuple(next(csv.reader(f))) == curation_list.columns, list_name

    def test_migration_seed_then_export_equals_csvs(self):
        export = self.api_client.get(path=reverse("curation-export")).json()

        for list_name in CURATION_LISTS:
            expected = sorted(_read_csv(list_name), key=lambda r: _key(list_name, r))
            actual = sorted(export[list_name], key=lambda r: _key(list_name, r))
            assert actual == expected, list_name

    def test_import_command_then_idempotent_upsert(self):
        total = CurationEntry.objects.count() + GenreEdgeRule.objects.count()
        # Migrated edges carry the decision ids of their former entries; the seed CSV carries its own.
        first = StringIO()
        call_command("import_curation_csvs", str(SEED_DIR), stdout=first)
        assert first.getvalue().startswith("0 created, ")
        out = StringIO()

        call_command("import_curation_csvs", str(SEED_DIR), stdout=out)

        assert out.getvalue().strip() == f"0 created, 0 updated, {total} unchanged"
        assert CurationEntry.objects.count() + GenreEdgeRule.objects.count() == total

    def test_import_command_changed_row_then_updated_with_history(self):
        entry = CurationEntry.objects.filter(list_name="theme_genres").first()
        old_updated_on = entry.updated_on
        CurationEntry.objects.filter(pk=entry.pk).update(reason="stale reason")
        out = StringIO()

        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            _write_header_only_lists(directory)
            shutil.copy(SEED_DIR / "theme_genres.csv", directory)
            call_command("import_curation_csvs", str(directory), stdout=out)

        assert out.getvalue().strip().startswith("0 created, 1 updated, ")
        entry.refresh_from_db()
        assert entry.reason != "stale reason"
        assert entry.updated_on is not None and entry.updated_on != old_updated_on
        history = HistoryEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(CurationEntry), content_uuid=entry.uuid
        )
        assert [h.action for h in history] == [HistoryAction.UPDATED]

    def test_import_command_rejects_frozen_regional_anchorings(self):
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            for path in SEED_DIR.glob("*.csv"):
                shutil.copy(path, directory)
            with (directory / "regional_anchorings.csv").open("a", encoding="utf-8") as f:
                f.write("Q11399,LOCAL:x,d-frozen,gold,testing\n")

            with pytest.raises(CommandError, match="Frozen: use place_anchorings"):
                call_command("import_curation_csvs", str(directory), stdout=StringIO())

    def test_import_command_rejects_new_overview(self):
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            for path in SEED_DIR.glob("*.csv"):
                shutil.copy(path, directory)
            with (directory / "genre_additions.csv").open("a", encoding="utf-8") as f:
                f.write("LOCAL:new-overview,true,music of X,d-new,gold,testing\n")
            total = CurationEntry.objects.count()

            with pytest.raises(CommandError, match="place_anchorings"):
                call_command("import_curation_csvs", str(directory), stdout=StringIO())

        assert CurationEntry.objects.count() == total

    def test_import_command_rejects_new_genre_under_overview(self):
        overview = "Q999999002"
        CurationEntry.objects.create(
            list_name="regional_overview_types",
            key=overview,
            values={"decision_id": "o", "decision_source": "gold", "overview_type": "current"},
            reason="testing",
        )
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            for path in SEED_DIR.glob("*.csv"):
                shutil.copy(path, directory)
            row = dict.fromkeys(EDGE_COLUMNS, "") | {
                "decision_id": "d-new-placement",
                "relation": "classification",
                "item_id": "Q999999001",
                "target_item_id": overview,
                "action": "assert",
                "reason": "testing",
            }
            with (directory / "genre_edges.csv").open("a", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, EDGE_COLUMNS).writerow(row)
            total = GenreEdgeRule.objects.count()

            with pytest.raises(CommandError, match="place_anchorings"):
                call_command("import_curation_csvs", str(directory), stdout=StringIO())

        assert GenreEdgeRule.objects.count() == total

    def test_import_command_rejects_new_overview_under_overview(self):
        item, target = "Q999999001", "Q999999002"
        for overview in (item, target):
            CurationEntry.objects.create(
                list_name="regional_overview_types",
                key=overview,
                values={"decision_id": f"o-{overview}", "decision_source": "gold", "overview_type": "current"},
                reason="testing",
            )
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            _write_header_only_lists(directory)
            row = {
                "decision_id": "d-new-placement",
                "relation": "classification",
                "item_id": item,
                "target_item_id": target,
                "action": "assert",
                "reason": "testing",
            }
            with (directory / "genre_edges.csv").open("a", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, EDGE_COLUMNS).writerow(row)

            with pytest.raises(CommandError, match="correct the place hierarchy"):
                call_command("import_curation_csvs", str(directory), stdout=StringIO())

        assert not GenreEdgeRule.objects.filter(item_id=item, target_item_id=target).exists()

    def test_import_command_bad_row_then_error_and_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            for path in SEED_DIR.glob("*.csv"):
                shutil.copy(path, directory)
            with (directory / "theme_genres.csv").open("a", encoding="utf-8") as f:
                f.write("bad-id,label,reason\n")
            total = CurationEntry.objects.count()

            try:
                call_command("import_curation_csvs", str(directory), stdout=StringIO())
            except CommandError as e:
                assert "theme_genres.csv" in str(e)
            else:
                raise AssertionError("expected CommandError")

        assert CurationEntry.objects.count() == total

    def test_import_location_aliases_checks_duplicates_and_final_stored_state(self):
        name = "location_aliases"
        CurationEntry.objects.upsert(name, {"alias_qid": "Q1", "canonical_qid": "Q2", "reason": "Same place"})
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            _write_header_only_lists(directory)
            file = directory / f"{name}.csv"
            header = "alias_qid,canonical_qid,reason\n"
            file.write_text(header + "Q2,Q3,r\nQ2,Q3,r\n", encoding="utf-8")
            with pytest.raises(CommandError, match="Duplicate location aliases: Q2"):
                call_command("import_curation_csvs", str(directory), stdout=StringIO())
            file.write_text(header + "Q2,Q3,r\n", encoding="utf-8")
            with pytest.raises(CommandError, match="Imported rule set is invalid: Location alias targets"):
                call_command("import_curation_csvs", str(directory), stdout=StringIO())
            assert list(CurationEntry.objects.filter(list_name=name).values_list("key", flat=True)) == ["Q1"]

            file.write_text(header + "Q2,Q3,r\nQ1,Q3,r\n", encoding="utf-8")
            call_command("import_curation_csvs", str(directory), stdout=StringIO())
            assert dict(CurationEntry.objects.filter(list_name=name).values_list("key", "values__canonical_qid")) == {
                "Q1": "Q3",
                "Q2": "Q3",
            }

    def test_b13_missing_list_file_then_error_without_substitution(self):
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            _write_header_only_lists(directory)
            (directory / "genre_edges.csv").unlink()

            try:
                call_command("import_curation_csvs", str(directory), stdout=StringIO())
            except CommandError as e:
                assert "genre_edges" in str(e)
            else:
                raise AssertionError("expected CommandError")
