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
from grow.reference import places as place_rules
from grow.reference.errors import ReferenceInvalid, ReferenceRefused
from grow.reference.models import Changeset, PlaceRedirect, ReferenceOwnership, RegionEdition
from grow.tmt_ids import mint
from tests.utils.ModelFixtureFactory import ModelFixtureFactory

pytestmark = pytest.mark.django_db

PLACE = "place"
# Cited by no other place of the fixture: retiring it breaks no rule but the citation one.
UNCITED = "Q3757"
FIXTURE = load_place_reference_fixture()["places"]


def stored(place_id: str, status: str = "active", **changes) -> dict:
    """The stored value of a fixture place, with the `tmtId` the seed gives it."""
    value = {**FIXTURE[place_id], **changes, "tmtId": mint("tmtp_", "the-music-tree/place/", place_id)}
    if status == "retired":
        return {**value, **place_rules.retirement(None, "withdrawn")}
    return {**value, "status": status}


def batch(places: dict) -> dict:
    return {(PLACE, place_id): value for place_id, value in places.items()}


def fixture_batch() -> dict:
    return {place_id: stored(place_id) for place_id in FIXTURE}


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
    changeset = service.create_changeset(
        author=actor, reason="manual", changes={(PLACE, "Q142"): stored("Q142", label="France (renamed)")}
    )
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
        (lambda places: places.update(Q6602=stored("Q6602", "retired")), ("retired_place", PLACE, "Q2000001")),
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

    changes = batch({UNCITED: stored(UNCITED, "retired")})
    assert refuse(changes) == [("place_cited_by_genre", PLACE, UNCITED)]


def test_retiring_an_uncited_place_is_accepted(importer):
    publish_import(batch(fixture_batch()))
    assert publish_import(batch({UNCITED: stored(UNCITED, "retired")})) == service.PublishedEditions(2, None)


def test_an_already_retired_cited_place_does_not_block_another_batch(importer):
    publish_import(batch({**fixture_batch(), UNCITED: stored(UNCITED, "retired")}))
    genre = ModelFixtureFactory(None).create_genre("Cited genre")
    GenreLocation.objects.create(genre=genre, kind="origin", place_id=UNCITED, sources=[])

    assert publish_import(
        batch({"Q104285": stored("Q104285", label="Occitania (renamed)")})
    ) == service.PublishedEditions(2, None)


@pytest.mark.parametrize("rules_version,expected", [("places-4", {"Q142"}), ("places-5", set(FIXTURE))])
def test_only_changed_places_are_shape_checked_under_the_same_rules(importer, monkeypatch, rules_version, expected):
    publish_import(batch(fixture_batch()))
    monkeypatch.setattr(domains, "RULES_VERSIONS", {domains.EditionKind.REGION: rules_version})
    checked = set()
    shape_error = place_reference._shape_error
    monkeypatch.setattr(
        place_reference, "_shape_error", lambda place_id, value: checked.add(place_id) or shape_error(place_id, value)
    )

    publish_import(batch({"Q142": stored("Q142", label="France (renamed)")}))

    assert checked == expected


def test_a_bad_changed_value_is_still_refused(importer):
    publish_import(batch(fixture_batch()))

    changes = batch({"Q142": stored("Q142", label=" ")})

    assert refuse(changes) == [("invalid_place", PLACE, "Q142")]


@pytest.mark.parametrize(
    "targets,code,object_id",
    [
        ({"Q1": "Q3", "Q2": "Q1"}, "redirect_target_missing", "Q1"),
        ({"Q1": "Q1"}, "redirect_cycle", "Q1"),
        ({"Q3": "Q2", "Q2": "Q1", "Q1": "Q2"}, "redirect_cycle", "Q1"),
    ],
)
def test_invalid_redirects_are_refused(importer, targets, code, object_id):
    assert refuse(batch({old_id: place_rules.retirement(target, "merged") for old_id, target in targets.items()})) == [
        (code, PLACE, object_id)
    ]
    assert not PlaceRedirect.objects.exists()


def test_a_reference_to_a_stub_reports_retired_place(importer):
    values = fixture_batch()
    values["Q46"] = place_rules.retirement("Q142", "merged")
    assert ("retired_place", PLACE, "Q142") in refuse(batch(values))


def test_retiring_a_published_place_keeps_its_facts(importer):
    publish_import(batch(fixture_batch()))
    assert refuse(
        batch({UNCITED: {**place_rules.retirement(None, "withdrawn"), "tmtId": stored(UNCITED)["tmtId"]}})
    ) == [("invalid_place", PLACE, UNCITED)]


def test_redirect_chains_are_flattened_and_keep_each_source_reason(importer):
    publish_import(
        batch(
            {
                **fixture_batch(),
                "Q1": place_rules.retirement("Q2", "first"),
                "Q2": place_rules.retirement(UNCITED, "second"),
            }
        )
    )
    assert list(PlaceRedirect.objects.order_by("old_id").values_list("old_id", "place_id", "reason")) == [
        ("Q1", UNCITED, "first"),
        ("Q2", UNCITED, "second"),
    ]

    publish_import(batch({UNCITED: stored(UNCITED, "retired")}))
    assert set(PlaceRedirect.objects.values_list("old_id", "place_id")) == {("Q1", None), ("Q2", None), (UNCITED, None)}


def test_a_cited_place_can_redirect_but_must_keep_resolving(importer):
    publish_import(batch(fixture_batch()))
    genre = ModelFixtureFactory(None).create_genre("Cited genre")
    GenreLocation.objects.create(genre=genre, kind="origin", place_id=UNCITED, sources=[])

    publish_import(batch({UNCITED: {**stored(UNCITED), **place_rules.retirement("Q104285", "merged")}}))
    assert PlaceRedirect.objects.get(old_id=UNCITED).place_id == "Q104285"
    assert refuse(batch({"Q104285": stored("Q104285", "retired")})) == [("place_cited_by_genre", PLACE, UNCITED)]
    assert PlaceRedirect.objects.get(old_id=UNCITED).place_id == "Q104285"


def test_reverting_a_redirect_removes_it_from_the_projection(importer, actor):
    publish_import(batch(fixture_batch()))
    ReferenceOwnership.objects.filter(domain="places").update(owner=ReferenceOwnership.Owner.GROW)
    changeset = service.create_changeset(
        author=actor,
        reason="merge",
        changes=batch({UNCITED: {**stored(UNCITED), **place_rules.retirement("Q104285", "merged")}}),
    )

    service.publish(changeset, actor=actor)
    assert PlaceRedirect.objects.get(old_id=UNCITED).place_id == "Q104285"
    service.publish(service.revert(changeset, actor=actor), actor=actor)
    assert not PlaceRedirect.objects.filter(old_id=UNCITED).exists()


def test_reverting_a_restored_stub_keeps_its_published_facts(importer, actor):
    stub = place_rules.retirement("Q104285", "merged")
    publish_import(batch({**fixture_batch(), UNCITED: stub}))
    ReferenceOwnership.objects.filter(domain="places").update(owner=ReferenceOwnership.Owner.GROW)
    changeset = service.create_changeset(
        author=actor,
        reason="restore",
        changes=batch({UNCITED: stored(UNCITED)}),
    )
    service.publish(changeset, actor=actor)

    inverse = service.revert(changeset, actor=actor)
    editions = service.publish(inverse, actor=actor)
    edition = RegionEdition.objects.get(pk=editions.region)
    assert service.load_content(edition)[PLACE][UNCITED] == {**stored(UNCITED), **stub}
    assert PlaceRedirect.objects.get(old_id=UNCITED).place_id == "Q104285"


@pytest.mark.parametrize(
    "change,code",
    [
        ({"tmtId": "tmtp_0000000000"}, "tmt_id_changed"),
        ({"tmtId": "nope"}, "invalid_tmt_id"),
        ({"tmtId": []}, "invalid_tmt_id"),
        ({"tmtId": mint("tmtp_", "the-music-tree/place/", "Q46")}, "duplicate_tmt_id"),
    ],
)
def test_a_published_tmt_id_cannot_be_changed(importer, change, code):
    publish_import(batch(fixture_batch()))

    problems = refuse(batch({"Q142": {**stored("Q142"), **change}}))

    assert code in [problem[0] for problem in problems]


def test_a_change_without_the_tmt_id_is_refused(importer):
    publish_import(batch(fixture_batch()))
    value = stored("Q142")
    del value["tmtId"]

    assert ("tmt_id_changed", PLACE, "Q142") in refuse(batch({"Q142": value}))


def test_reverting_a_rename_gives_the_id_back(importer, actor):
    publish_import(batch(fixture_batch()))
    ReferenceOwnership.objects.filter(domain="places").update(owner=ReferenceOwnership.Owner.GROW)
    original = stored(UNCITED)
    source = {**original, **place_rules.retirement("Q999999", "renamed")}
    del source["tmtId"]
    rename = service.create_changeset(
        author=actor, reason="rename", changes=batch({UNCITED: source, "Q999999": original})
    )
    service.publish(rename, actor=actor)

    inverse = service.revert(rename, actor=actor)
    reverted = service.publish(inverse, actor=actor)

    values = service.load_content(RegionEdition.objects.get(pk=reverted.region))[PLACE]
    assert values[UNCITED] == original
    assert "tmtId" not in values["Q999999"]
    assert (values["Q999999"]["status"], values["Q999999"]["replacedBy"]) == ("retired", UNCITED)
    assert PlaceRedirect.objects.get(old_id="Q999999").place_id == UNCITED

    redone = service.publish(service.revert(inverse, actor=actor), actor=actor)

    values = service.load_content(RegionEdition.objects.get(pk=redone.region))[PLACE]
    assert (values["Q999999"]["status"], values["Q999999"]["tmtId"]) == ("active", original["tmtId"])
    assert (values[UNCITED]["replacedBy"], values[UNCITED].get("tmtId")) == ("Q999999", None)


def test_reverting_the_restore_of_a_place_retired_without_an_id_keeps_the_new_one(importer, actor):
    retired = {**stored(UNCITED), **place_rules.retirement("Q104285", "merged")}
    del retired["tmtId"]
    publish_import(batch({**fixture_batch(), UNCITED: retired}))
    ReferenceOwnership.objects.filter(domain="places").update(owner=ReferenceOwnership.Owner.GROW)
    changeset = service.create_changeset(author=actor, reason="restore", changes=batch({UNCITED: stored(UNCITED)}))
    service.publish(changeset, actor=actor)

    editions = service.publish(service.revert(changeset, actor=actor), actor=actor)

    values = service.load_content(RegionEdition.objects.get(pk=editions.region))[PLACE]
    assert values[UNCITED] == {**retired, "tmtId": stored(UNCITED)["tmtId"]}
