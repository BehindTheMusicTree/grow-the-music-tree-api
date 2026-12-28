import copy
import io
import json

import pytest
from django.core.management import CommandError, call_command
from the_music_tree_grow_contracts.vectors import load_place_reference_fixture

from grow.genre_graph.models import GenreLocation
from grow.reference import domains, service
from grow.reference.errors import ReferenceInvalid, ReferenceRefused
from grow.reference.models import Changeset, ReferenceOwnership, ReferenceState, RegionEdition, Revision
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

    assert seed_places(document(rename_and_drop), dry_run=False) == SeedReport(0, 1, 1, total - 2, 2)
    assert current_places()[UNCITED]["status"] == "retired"
    assert current_places()[UNCITED]["replacedBy"] is None
    assert current_places()["Q142"]["label"] == "France (renamed)"

    # A place already retired and still missing is unchanged.
    assert seed_places(document(rename_and_drop), dry_run=False) == SeedReport(0, 0, 0, total, None)

    assert seed_places(document(), dry_run=False) == SeedReport(0, 2, 0, total - 2, 3)
    assert current_places()[UNCITED]["status"] == "active"
    assert "replacedBy" not in current_places()[UNCITED]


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
        seed_places(document(lambda d: d["places"].pop(UNCITED)), dry_run=dry_run)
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


def test_the_seed_locks_the_state_first_so_places_must_not_need_the_gate():
    assert not domains.PLACES.needs_catalogue_gate
