import copy
import io
import json

import pytest
from django.core.management import CommandError, call_command
from the_music_tree_grow_contracts.vectors import load_place_reference_fixture

from grow.genre_graph.models import GenreLocation
from grow.model.region_map.RegionMapPlace import RegionMapPlace
from grow.reference import domains, service
from grow.reference.errors import ReferenceInvalid, ReferenceRefused
from grow.reference.models import Changeset, PlaceRedirect, ReferenceOwnership, ReferenceState, RegionEdition, Revision
from grow.reference.seed import SeedRefused, SeedReport, seed_places
from tests.integration.reference.test_places import UNCITED
from tests.utils.ModelFixtureFactory import ModelFixtureFactory

pytestmark = pytest.mark.django_db


def document(mutate=None) -> dict:
    value = copy.deepcopy(load_place_reference_fixture())
    if mutate:
        mutate(value)
    return value


def current_places() -> dict:
    state = ReferenceState.objects.get(pk=1)
    return service.load_content(state.current_region)["place"]


def written() -> tuple[int, int, int]:
    return Changeset.objects.count(), Revision.objects.count(), RegionEdition.objects.count()


def rename_and_drop(value: dict) -> None:
    value["places"]["Q142"]["label"] = "France (renamed)"
    del value["places"][UNCITED]


def test_the_fixture_seeds_the_first_edition_with_the_same_places(importer):
    total = len(document()["places"])

    assert seed_places(document(), dry_run=False) == SeedReport(total, 0, 0, 0, 1)

    assert current_places() == {key: {**value, "status": "active"} for key, value in document()["places"].items()}
    assert Changeset.objects.get().reason == "Seed from pipeline run fixture"


def test_seeding_the_same_document_again_writes_nothing(importer):
    seed_places(document(), dry_run=False)
    before = written()

    assert seed_places(document(), dry_run=False) == SeedReport(0, 0, 0, len(document()["places"]), None)
    assert written() == before


def test_only_the_differences_are_published_and_a_missing_place_returns(importer):
    total = len(document()["places"])
    seed_places(document(), dry_run=False)

    result = seed_places(document(rename_and_drop), dry_run=False, retire_missing="Withdrawn from the source")
    assert result == SeedReport(0, 1, 1, total - 2, 2)
    assert current_places()[UNCITED]["status"] == "retired"
    assert current_places()[UNCITED]["replacedBy"] is None
    assert current_places()[UNCITED]["retirementReason"] == "Withdrawn from the source"
    assert current_places()["Q142"]["label"] == "France (renamed)"

    # A place already retired and still missing is unchanged.
    assert seed_places(document(rename_and_drop), dry_run=False) == SeedReport(0, 0, 0, total, None)

    assert seed_places(document(), dry_run=False) == SeedReport(0, 2, 0, total - 2, 3)
    assert current_places()[UNCITED]["status"] == "active"
    assert "replacedBy" not in current_places()[UNCITED]


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_seed_without_differences_rebuilds_the_redirects(importer, dry_run):
    seed_places(document(), dry_run=False)
    seed_places(document(rename_and_drop), dry_run=False, retire_missing="Withdrawn from the source")
    PlaceRedirect.objects.all().delete()

    assert seed_places(document(rename_and_drop), dry_run=dry_run).edition is None
    assert list(PlaceRedirect.objects.values_list("old_id", flat=True)) == ([] if dry_run else [UNCITED])


def test_an_invalid_document_is_refused(importer):
    with pytest.raises(SeedRefused):
        seed_places(document(lambda d: d["places"]["Q142"].update(label=" ")), dry_run=False)
    assert written() == (0, 0, 0)


def test_an_unknown_credit_is_refused(importer):
    def add_credit(value):
        value["credits"].append({**value["credits"][0], "credit": "Someone else"})

    with pytest.raises(SeedRefused) as error:
        seed_places(document(add_credit), dry_run=False)
    assert error.value.errors == ["unknown credit: Someone else"]
    assert written() == (0, 0, 0)


@pytest.mark.parametrize("dry_run", [False, True])
def test_retiring_a_place_a_genre_cites_writes_nothing(importer, dry_run):
    seed_places(document(), dry_run=False)
    genre = ModelFixtureFactory(None).create_genre("Cited genre")
    GenreLocation.objects.create(genre=genre, kind="origin", place_id=UNCITED, sources=[])
    before = written()

    with pytest.raises(ReferenceInvalid) as error:
        seed_places(document(lambda d: d["places"].pop(UNCITED)), dry_run=dry_run, retire_missing="Withdrawn")
    assert [p.code for p in error.value.problems] == ["place_cited_by_genre"]
    assert written() == before


def test_places_owned_by_grow_refuse_the_seed(importer):
    ReferenceOwnership.objects.filter(domain="places").update(owner=ReferenceOwnership.Owner.GROW)

    with pytest.raises(ReferenceRefused) as error:
        seed_places(document(), dry_run=False)
    assert error.value.code == "domain_not_owned"
    assert written() == (0, 0, 0)


def test_a_dry_run_counts_and_writes_nothing(importer):
    total = len(document()["places"])

    assert seed_places(document(), dry_run=True) == SeedReport(total, 0, 0, 0, None)
    assert written() == (0, 0, 0)


def test_the_command_reads_standard_input(importer, monkeypatch):
    stdin = io.TextIOWrapper(io.BytesIO(json.dumps(document()).encode()))
    monkeypatch.setattr("sys.stdin", stdin)
    out = io.StringIO()

    call_command("seed_region_reference", "-", stdout=out)

    assert "skipped Q1: uncovered_split Q2" in out.getvalue()
    assert "published region edition 1" in out.getvalue()


def test_the_command_lists_the_problems(importer, tmp_path):
    path = tmp_path / "places.json"
    path.write_text(json.dumps(document(lambda d: d["places"]["Q142"].update(label=" "))), encoding="utf-8")

    with pytest.raises(CommandError, match="Q142: invalid_place"):
        call_command("seed_region_reference", str(path))
    path.write_text("{", encoding="utf-8")
    with pytest.raises(CommandError):
        call_command("seed_region_reference", str(path))


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_missing_place_without_a_decision_blocks_the_whole_seed(importer, dry_run):
    seed_places(document(), dry_run=False)
    before = written()

    with pytest.raises(SeedRefused) as error:
        seed_places(document(rename_and_drop), dry_run=dry_run)

    assert error.value.errors == [f"{UNCITED}: missing_place, redirect or retire it"]
    assert written() == before
    assert not PlaceRedirect.objects.exists()


def test_initial_seed_projects_stubs_from_region_map_aliases(importer):
    RegionMapPlace.objects.bulk_create(
        [
            RegionMapPlace(identifier="ne:old-id", place_id="Q142"),
            RegionMapPlace(identifier="Q1", place_id="Q142"),
            RegionMapPlace(identifier="Q142", place_id="Q142"),
            RegionMapPlace(identifier="Q2", place_id="Q3"),
            RegionMapPlace(identifier="Q884", place_id="Q884@1910"),
        ]
    )

    report = seed_places(document(), dry_run=False)

    assert report.redirected == 2
    assert report.notices == ("Q884: ignoring region map alias for a place split into periods",)
    assert set(PlaceRedirect.objects.values_list("old_id", "place_id")) == {("Q1", "Q142"), ("ne:old-id", "Q142")}
    assert current_places()["ne:old-id"] == {
        "status": "retired",
        "replacedBy": "Q142",
        "retirementReason": "accepted identifier in the region map",
    }
    before = written()
    assert seed_places(document(), dry_run=False).edition is None
    assert written() == before


def test_an_alias_explains_a_missing_place_but_cannot_replace_a_stored_decision(importer):
    seed_places(document(), dry_run=False)
    RegionMapPlace.objects.create(identifier=UNCITED, place_id="Q142")
    next_document = document(rename_and_drop)

    assert seed_places(next_document, dry_run=False).redirected == 1
    assert PlaceRedirect.objects.get(old_id=UNCITED).place_id == "Q142"
    decisions = {UNCITED: {"replacedBy": "Q104285", "reason": "Canonical place corrected"}}
    assert seed_places(next_document, dry_run=False, decisions=decisions).redirected == 1
    assert PlaceRedirect.objects.get(old_id=UNCITED).place_id == "Q104285"
    before = written()
    assert seed_places(next_document, dry_run=False, decisions=decisions).edition is None
    report = seed_places(next_document, dry_run=False)
    assert report.notices == (f"{UNCITED}: keeping stored retirement instead of region map alias to Q142",)
    assert written() == before


def split_place(doc):
    original = doc["places"].pop(UNCITED)
    doc["places"][f"{UNCITED}@1800"] = {**original, "startYear": 1800, "endYear": 1900}
    doc["places"][f"{UNCITED}@1900"] = {**original, "startYear": 1900}


def test_a_split_needs_an_explicit_decision_even_with_an_alias_and_retire_missing(importer):
    seed_places(document(), dry_run=False)
    RegionMapPlace.objects.create(identifier=UNCITED, place_id=f"{UNCITED}@1800")
    next_document = document(split_place)
    before = written()

    with pytest.raises(SeedRefused) as error:
        seed_places(next_document, dry_run=True, retire_missing="Withdrawn")

    assert error.value.errors == [
        f"{UNCITED}: missing_place, choose a period or retire it: {UNCITED}@1800, {UNCITED}@1900"
    ]
    assert written() == before
    decisions = {UNCITED: {"replacedBy": f"{UNCITED}@1800", "reason": "Original period"}}
    assert seed_places(next_document, dry_run=False, decisions=decisions).redirected == 1
    assert PlaceRedirect.objects.get(old_id=UNCITED).place_id == f"{UNCITED}@1800"


def test_a_redirected_id_requires_an_explicit_restore_if_the_document_brings_it_back(importer):
    seed_places(document(), dry_run=False)
    decisions = {UNCITED: {"replacedBy": "Q142", "reason": "merged"}}
    seed_places(document(rename_and_drop), dry_run=False, decisions=decisions)
    before = written()

    with pytest.raises(SeedRefused) as error:
        seed_places(document(), dry_run=False)

    assert error.value.errors == [f"{UNCITED}: redirect_is_published_place"]
    assert written() == before
    assert seed_places(document(), dry_run=False, restore={UNCITED}).edition == 3
    assert not PlaceRedirect.objects.filter(old_id=UNCITED).exists()


def test_seed_collects_errors_from_published_decisions_and_unexplained_disappearances(importer):
    seed_places(document(), dry_run=False)
    before = written()
    decisions = {"Q142": {"replacedBy": None, "reason": "withdrawn"}}

    with pytest.raises(SeedRefused) as error:
        seed_places(document(rename_and_drop), dry_run=False, decisions=decisions)

    assert error.value.errors == [
        "Q142: redirect_is_published_place",
        f"{UNCITED}: missing_place, redirect or retire it",
    ]
    assert written() == before


@pytest.mark.parametrize("decisions", [[], {"Q3": {}}, {"Q3": {"replacedBy": 3, "reason": "bad target"}}])
def test_invalid_decisions_are_refused(importer, decisions):
    with pytest.raises(SeedRefused, match=r"decisions must be|expected replacedBy"):
        seed_places(document(), dry_run=False, decisions=decisions)
    assert written() == (0, 0, 0)


def test_the_command_reads_decisions_from_a_file(importer, tmp_path):
    path = tmp_path / "places.json"
    path.write_text(json.dumps(document()), encoding="utf-8")
    decisions = tmp_path / "decisions.json"
    decisions.write_text(json.dumps({"Q1": {"replacedBy": None, "reason": "Not a place"}}), encoding="utf-8")
    out = io.StringIO()

    call_command("seed_region_reference", str(path), "--decisions", str(decisions), stdout=out)

    assert "0 redirected, 1 retired" in out.getvalue()
    assert PlaceRedirect.objects.get(old_id="Q1").place_id is None


def test_the_seed_locks_the_state_first_so_places_must_not_need_the_gate():
    assert not domains.PLACES.needs_catalogue_gate
