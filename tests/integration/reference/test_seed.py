import copy
import io
import json

import pytest
from django.core.management import CommandError, call_command
from the_music_tree_grow_contracts.vectors import load_place_reference_fixture

from grow.genre_graph.models import GenreLocation
from grow.model.region_map.RegionMapPlace import RegionMapPlace
from grow.reference import domains, place_tmt_ids, places, seed, service
from grow.reference.errors import ReferenceInvalid, ReferenceRefused
from grow.reference.models import Changeset, PlaceRedirect, ReferenceOwnership, ReferenceState, RegionEdition, Revision
from grow.reference.seed import SeedRefused, SeedReport, seed_places
from tests.integration.reference.test_places import UNCITED, batch, publish_import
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


def without_tmt_ids(places: dict) -> dict:
    return {key: {k: v for k, v in value.items() if k != "tmtId"} for key, value in places.items()}


def written() -> tuple[int, int, int]:
    return Changeset.objects.count(), Revision.objects.count(), RegionEdition.objects.count()


def rename_and_drop(value: dict) -> None:
    value["places"]["Q142"]["label"] = "France (renamed)"
    del value["places"][UNCITED]


def test_the_fixture_seeds_the_first_edition_with_the_same_places(importer):
    total = len(document()["places"])

    assert seed_places(document(), dry_run=False) == SeedReport(total, 0, 0, 0, 1)

    assert without_tmt_ids(current_places()) == {
        key: {**v, "status": "active"} for key, v in document()["places"].items()
    }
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
    decisions = {UNCITED: {"replacedBy": "Q104285", "reason": "Canonical place corrected", "operation": "merge"}}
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
    original_id = current_places()[UNCITED]["tmtId"]
    before = written()

    with pytest.raises(SeedRefused) as error:
        seed_places(next_document, dry_run=True, retire_missing="Withdrawn")

    assert error.value.errors == [
        f"{UNCITED}: missing_place, choose a period or retire it: {UNCITED}@1800, {UNCITED}@1900"
    ]
    assert written() == before
    decisions = {UNCITED: {"replacedBy": f"{UNCITED}@1800", "reason": "Original period", "operation": "rename"}}
    assert seed_places(next_document, dry_run=False, decisions=decisions).redirected == 1
    assert PlaceRedirect.objects.get(old_id=UNCITED).place_id == f"{UNCITED}@1800"
    first = current_places()[f"{UNCITED}@1800"]
    second = current_places()[f"{UNCITED}@1900"]
    assert first["identifiers"]["wikidata"] == second["identifiers"]["wikidata"] == [UNCITED]
    assert first["tmtId"] == original_id != second["tmtId"]


def test_a_redirected_id_requires_an_explicit_restore_if_the_document_brings_it_back(importer):
    seed_places(document(), dry_run=False)
    decisions = {UNCITED: {"replacedBy": "Q142", "reason": "merged", "operation": "merge"}}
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


def tmt_ids() -> dict:
    return {key: value.get("tmtId") for key, value in current_places().items()}


def renaming(to: str = "Q999999"):
    def mutate(value: dict) -> None:
        value["places"][to] = value["places"].pop(UNCITED)

    return mutate


def decision(operation: str, to: str = "Q999999") -> dict:
    return {UNCITED: {"replacedBy": to, "reason": "Changed upstream", "operation": operation}}


def test_each_place_gets_one_id_minted_from_its_key(importer):
    seed_places(document(), dry_run=False)

    ids = tmt_ids()
    assert len(set(ids.values())) == len(document()["places"])
    assert ids["Q142"] == "tmtp_yscftt799m"


def test_a_change_of_facts_keeps_the_id(importer):
    seed_places(document(), dry_run=False)
    before = tmt_ids()

    changed = document(lambda d: d["places"]["Q142"].update(label="France (renamed)"))
    assert seed_places(changed, dry_run=False).updated == 1
    assert tmt_ids() == before


def test_a_rename_moves_the_id_and_replays_without_change(importer):
    seed_places(document(), dry_run=False)
    tmt_id = tmt_ids()[UNCITED]

    for _ in range(2):
        seed_places(document(renaming()), dry_run=False, decisions=decision("rename"))
        assert tmt_ids()["Q999999"] == tmt_id
        assert tmt_ids()[UNCITED] is None
    assert seed_places(document(renaming()), dry_run=False, decisions=decision("rename")).edition is None

    seed_places(document(), dry_run=False, restore={UNCITED}, retire_missing="Back to the first key")
    assert tmt_ids()["Q999999"] == tmt_id
    assert tmt_ids()[UNCITED] not in (None, tmt_id)


def test_a_merge_keeps_the_id_on_the_redirect_and_restore_gives_it_back(importer):
    seed_places(document(), dry_run=False)
    before = tmt_ids()

    seed_places(document(rename_and_drop), dry_run=False, decisions=decision("merge", "Q142"))
    assert tmt_ids() == before

    seed_places(document(), dry_run=False, restore={UNCITED})
    assert tmt_ids() == before


@pytest.mark.parametrize(
    "decisions,problem",
    [
        (decision("rename", "Q142"), "rename_target_has_tmt_id"),
        (decision("rename", "Q888888"), "rename_target_not_in_document"),
    ],
)
def test_an_impossible_rename_is_refused(importer, decisions, problem):
    seed_places(document(), dry_run=False)

    with pytest.raises(SeedRefused, match=problem):
        seed_places(document(rename_and_drop), dry_run=False, decisions=decisions)


def test_two_places_cannot_rename_into_one(importer):
    seed_places(document(), dry_run=False)

    def mutate(value: dict) -> None:
        renaming()(value)
        value["places"].pop("Q12544", None)

    decisions = decision("rename") | {"Q12544": {"replacedBy": "Q999999", "reason": "same", "operation": "rename"}}
    with pytest.raises(SeedRefused, match="rename_target_shared"):
        seed_places(document(mutate), dry_run=False, decisions=decisions)


@pytest.mark.parametrize(
    "value",
    [
        {"replacedBy": "Q142", "reason": "merged"},
        {"replacedBy": "Q142", "reason": "merged", "operation": "split"},
        {"replacedBy": None, "reason": "withdrawn", "operation": "merge"},
    ],
)
def test_a_decision_with_the_wrong_operation_is_refused(importer, value):
    with pytest.raises(SeedRefused, match="operation"):
        seed_places(document(), dry_run=False, decisions={UNCITED: value})


@pytest.mark.parametrize("sources", [1, 2])
def test_a_region_map_alias_renames_a_single_new_target_and_merges_otherwise(importer, sources):
    seed_places(document(), dry_run=False)
    before = tmt_ids()
    replaced = [UNCITED, "Q12544"][:sources]
    RegionMapPlace.objects.bulk_create(RegionMapPlace(identifier=place_id, place_id="Q999999") for place_id in replaced)

    def mutate(value: dict) -> None:
        renaming()(value)
        for place_id in replaced[1:]:
            value["places"].pop(place_id)

    seed_places(document(mutate), dry_run=False)

    after = tmt_ids()
    if sources == 1:
        assert (after["Q999999"], after[UNCITED]) == (before[UNCITED], None)
    else:
        assert {key: after[key] for key in replaced} == {key: before[key] for key in replaced}
        assert after["Q999999"] not in before.values()


def test_places_published_without_an_id_get_one(importer, monkeypatch):
    with monkeypatch.context() as earlier:
        earlier.setattr(place_tmt_ids, "assign", lambda *args: None)
        earlier.setattr(place_tmt_ids, "problems", lambda values: [])
        seed_places(document(), dry_run=False)

    assert seed_places(document(), dry_run=False).updated == len(document()["places"])
    assert tmt_ids()["Q142"] == "tmtp_yscftt799m"
    assert seed_places(document(), dry_run=False).edition is None


def publish_before_wikidata(monkeypatch, *, retired: tuple[str, ...] = ()) -> None:
    """Publish the fixture as stored before `identifiers.wikidata` and `tmtId`."""
    values = {}
    for place_id, facts in document()["places"].items():
        del facts["identifiers"]["wikidata"]
        state = places.retirement(None, "Withdrawn") if place_id in retired else {"status": "active"}
        values[place_id] = {**facts, **state}
    with monkeypatch.context() as earlier:
        earlier.setattr(places, "place_problems", lambda *args, **kwargs: [])
        earlier.setattr(place_tmt_ids, "problems", lambda values: [])
        earlier.setitem(domains.RULES_VERSIONS, domains.EditionKind.REGION, "places-3")
        publish_import(batch(values))


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_place_retired_before_wikidata_does_not_block_the_seed(importer, monkeypatch, dry_run):
    publish_before_wikidata(monkeypatch, retired=(UNCITED,))
    total = len(document()["places"])

    result = seed_places(document(rename_and_drop), dry_run=dry_run)

    assert result == SeedReport(0, total, 0, 0, None if dry_run else 2)
    if not dry_run:
        assert current_places()[UNCITED]["identifiers"]["wikidata"] == [UNCITED]
        assert seed_places(document(rename_and_drop), dry_run=False).edition is None


def test_a_place_published_before_wikidata_can_be_retired(importer, monkeypatch):
    publish_before_wikidata(monkeypatch)
    total = len(document()["places"])

    result = seed_places(document(rename_and_drop), dry_run=False, retire_missing="Withdrawn from the source")

    assert result == SeedReport(0, total - 1, 1, 0, 2)
    assert current_places()[UNCITED]["status"] == "retired"
    assert current_places()[UNCITED]["identifiers"]["wikidata"] == [UNCITED]


@pytest.mark.parametrize("place_id,wikidata", [("Q1", ["Q1"]), ("Q1@1900", ["Q1"]), ("ne:old-id", [])])
def test_wikidata_of_an_old_place_comes_from_a_bare_item_key(place_id, wikidata):
    assert seed._with_wikidata(place_id, {"identifiers": {}}) == {"identifiers": {"wikidata": wikidata}}
