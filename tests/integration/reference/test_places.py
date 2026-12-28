"""The `places` domain on the real engine: the pipeline publishes places, and the rules of the contract refuse a bad batch.

Each contract rule is tested in `packages/grow-contracts/tests`; here, one batch per family proves the engine refuses it
with the same code and writes nothing.
"""

import copy

import pytest
from the_music_tree_grow_contracts import place_reference
from the_music_tree_grow_contracts.vectors import load_place_reference_fixture

from grow.genre_graph.models import GenreLocation
from grow.reference import domains, service
from grow.reference.errors import ReferenceInvalid, ReferenceRefused
from grow.reference.models import Changeset, RegionEdition
from tests.utils.ModelFixtureFactory import ModelFixtureFactory

pytestmark = pytest.mark.django_db

PLACE = "place"
# Cited by no other place of the fixture: retiring it breaks no rule but the citation one.
UNCITED = "Q3757"
FIXTURE = load_place_reference_fixture()["places"]


def stored(value: dict, status: str = "active") -> dict:
    # The engine stores `replacedBy` on retired values only.
    if status == "retired":
        return {**value, "status": status, "replacedBy": None}
    return {**value, "status": status}


def batch(places: dict) -> dict:
    return {(PLACE, place_id): value for place_id, value in places.items()}


def fixture_batch() -> dict:
    return {place_id: stored(value) for place_id, value in FIXTURE.items()}


def publish_import(changes: dict):
    changeset = service.create_changeset(author=None, reason="import", changes=changes, origin="import")
    return service.publish(changeset, actor=None)


def refuse(changes: dict) -> list[tuple[str, str, str]]:
    """Publishing `changes` as an import is refused; nothing is written. Returns the problems' (code, type, id)."""
    changeset = service.create_changeset(author=None, reason="import", changes=changes, origin="import")
    regions = RegionEdition.objects.count()
    with pytest.raises(ReferenceInvalid) as error:
        service.publish(changeset, actor=None)
    assert RegionEdition.objects.count() == regions
    changeset.refresh_from_db()
    assert changeset.status == Changeset.Status.DRAFT
    return [(p.code, p.object_type, p.object_id) for p in error.value.problems]


def test_the_fixture_publishes_as_the_first_region_edition(importer):
    assert publish_import(batch(fixture_batch())) == service.PublishedEditions(1, None)


def test_a_manual_change_to_places_is_refused(importer, actor):
    publish_import(batch(fixture_batch()))
    renamed = {**FIXTURE["Q142"], "label": "France (renamed)"}
    changeset = service.create_changeset(author=actor, reason="manual", changes={(PLACE, "Q142"): stored(renamed)})
    with pytest.raises(ReferenceRefused) as error:
        service.publish(changeset, actor=actor)
    assert error.value.code == "domain_not_owned"


@pytest.mark.parametrize(
    "mutate,expected",
    [
        # A label that is blank once trimmed: a shape rule, so the batch stops at `invalid_place`.
        (lambda places: places["Q142"].update(label=" "), ("invalid_place", PLACE, "Q142")),
        # A partOf naming a place absent from the batch.
        (lambda places: places.pop("Q46"), ("unknown_place", PLACE, "Q142")),
        # A place still linked to an active parent that is being retired.
        (lambda places: places.update(Q6602=stored(FIXTURE["Q6602"], "retired")), ("retired_place", PLACE, "Q2000001")),
        # A drawn place with neither a partition, a recipe, Natural Earth nor an exemption.
        (lambda places: places["Q1518229"].update(noGeometry=None), ("outline_missing", PLACE, "Q1518229")),
    ],
)
def test_a_batch_breaking_a_rule_is_refused_and_writes_nothing(importer, mutate, expected):
    places = fixture_batch()
    mutate(places)
    problems = refuse(batch(places))
    assert expected in problems, problems


def test_retiring_a_place_a_genre_cites_is_refused(importer):
    publish_import(batch(fixture_batch()))
    genre = ModelFixtureFactory(None).create_genre("Cited genre")
    GenreLocation.objects.create(genre=genre, kind="origin", place_id=UNCITED, sources=[])

    changes = batch({UNCITED: stored(FIXTURE[UNCITED], status="retired")})
    assert refuse(changes) == [("place_cited_by_genre", PLACE, UNCITED)]


def test_retiring_an_uncited_place_is_accepted(importer):
    publish_import(batch(fixture_batch()))
    assert publish_import(batch({UNCITED: stored(FIXTURE[UNCITED], status="retired")})) == service.PublishedEditions(
        2, None
    )


def test_an_already_retired_cited_place_does_not_block_another_batch(importer):
    publish_import(batch({**fixture_batch(), UNCITED: stored(FIXTURE[UNCITED], status="retired")}))
    genre = ModelFixtureFactory(None).create_genre("Cited genre")
    GenreLocation.objects.create(genre=genre, kind="origin", place_id=UNCITED, sources=[])

    relabelled = copy.deepcopy(FIXTURE["Q104285"])
    relabelled["label"] = "Occitania (renamed)"
    assert publish_import(batch({"Q104285": stored(relabelled)})) == service.PublishedEditions(2, None)


@pytest.mark.parametrize("rules_version,expected", [("places-1", {"Q142"}), ("places-2", set(FIXTURE))])
def test_only_changed_places_are_shape_checked_under_the_same_rules(importer, monkeypatch, rules_version, expected):
    publish_import(batch(fixture_batch()))
    monkeypatch.setattr(domains, "RULES_VERSIONS", {domains.EditionKind.REGION: rules_version})
    checked = set()
    shape_error = place_reference._shape_error
    monkeypatch.setattr(
        place_reference, "_shape_error", lambda place_id, value: checked.add(place_id) or shape_error(place_id, value)
    )

    publish_import(batch({"Q142": stored({**FIXTURE["Q142"], "label": "France (renamed)"})}))

    assert checked == expected


def test_a_bad_changed_value_is_still_refused(importer):
    publish_import(batch(fixture_batch()))

    changes = batch({"Q142": stored({**FIXTURE["Q142"], "label": " "})})

    assert refuse(changes) == [("invalid_place", PLACE, "Q142")]
