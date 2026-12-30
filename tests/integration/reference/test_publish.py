import pytest

from grow.reference import domains, service
from grow.reference.errors import EditionConflict, ReferenceInvalid, ReferenceRefused
from grow.reference.models import Changeset, GenreEdition, ReferenceState, RegionEdition, Revision
from tests.integration.reference import fakes
from tests.integration.reference.fakes import G1, GENRE, PLACE, Q1, Q2

pytestmark = pytest.mark.django_db


def draft(actor, changes, **kwargs):
    return service.create_changeset(author=actor, reason="review", changes=changes, **kwargs)


def publish(actor, changes, **kwargs):
    return service.publish(draft(actor, changes, **kwargs), actor=actor)


def end(value):
    return {**Q1, "end": value}


def counts():
    return (RegionEdition.objects.count(), GenreEdition.objects.count())


def assert_refused_by_preview_and_publish(changeset, actor, problems):
    preview = service.preview(changeset)
    assert preview.problems == problems
    before = counts()
    with pytest.raises(ReferenceInvalid) as error:
        service.publish(changeset, actor=actor)
    assert error.value.problems == problems
    assert counts() == before
    changeset.refresh_from_db()
    assert changeset.status == Changeset.Status.DRAFT


def test_region_change_creates_an_identical_genre_edition(seeded, actor):
    _, g58 = seeded
    changeset = draft(actor, {(PLACE, "Q1"): end(1920)})

    preview = service.preview(changeset)
    assert (preview.region_changes, preview.genre_changes, preview.conflicts, preview.problems) == (True, True, [], [])
    assert counts() == (1, 1)

    published = service.publish(changeset, actor=actor)

    assert published == service.PublishedEditions(13, 59)
    g59 = GenreEdition.objects.get(number=59)
    assert (g59.content_id, g59.region_edition_id) == (g58.content_id, 13)
    assert service.load_content(RegionEdition.objects.get(number=13))[PLACE]["Q1"] == end(1920)
    changeset.refresh_from_db()
    assert (changeset.status, changeset.published_by) == (Changeset.Status.PUBLISHED, actor)
    state = ReferenceState.objects.get(pk=1)
    assert (state.current_region_id, state.current_genre_id) == (13, 59)


def test_genre_change_creates_no_region_edition(seeded, actor):
    assert publish(actor, {(GENRE, "g1"): {**G1, "places": ["Q2"]}}) == service.PublishedEditions(None, 59)
    assert GenreEdition.objects.get(number=59).region_edition_id == 12
    assert not RegionEdition.objects.filter(number=13).exists()


def test_retiring_a_cited_place_is_refused_and_writes_nothing(seeded, actor):
    changeset = draft(
        actor, {(PLACE, "Q1"): {**Q1, "status": "retired", "replacedBy": None, "retirementReason": "withdrawn"}}
    )

    assert_refused_by_preview_and_publish(
        changeset, actor, [fakes.Problem("place_cited_by_genre", PLACE, "Q1", {"genres": ["g1"]})]
    )


def test_retiring_a_place_with_its_genre_corrected(seeded, actor):
    changes = {
        (PLACE, "Q1"): {**Q1, "status": "retired", "replacedBy": "Q2", "retirementReason": "merged"},
        (GENRE, "g1"): {**G1, "places": ["Q2"]},
    }

    assert publish(actor, changes) == service.PublishedEditions(13, 59)


def test_same_object_changed_since_the_base_conflicts(seeded, actor):
    stale = draft(actor, {(PLACE, "Q1"): end(1921)})
    publish(actor, {(PLACE, "Q1"): end(1920)})
    expected = [service.Conflict(PLACE, "Q1", base=Q1, current=end(1920), proposed=end(1921))]

    assert service.preview(stale).conflicts == expected
    with pytest.raises(EditionConflict) as error:
        service.publish(stale, actor=actor)

    assert error.value.conflicts == expected
    assert counts() == (2, 2)


def test_other_objects_are_checked_again_then_published(seeded, actor):
    stale = draft(actor, {(PLACE, "Q2"): {**Q2, "end": 2000}})
    publish(actor, {(PLACE, "Q1"): end(1920)})

    assert service.publish(stale, actor=actor) == service.PublishedEditions(14, 60)
    places = service.load_content(RegionEdition.objects.get(number=14))[PLACE]
    assert (places["Q1"]["end"], places["Q2"]["end"]) == (1920, 2000)


def test_other_objects_invalid_against_the_new_edition(seeded, actor):
    stale = draft(actor, {(GENRE, "g1"): {**G1, "places": ["Q2"]}})
    publish(actor, {(PLACE, "Q2"): {**Q2, "status": "retired", "replacedBy": None, "retirementReason": "withdrawn"}})

    assert_refused_by_preview_and_publish(
        stale, actor, [fakes.Problem("place_cited_by_genre", PLACE, "Q2", {"genres": ["g1"]})]
    )


def test_revert_of_a_modification_restores_the_content(seeded, actor):
    r12, g58 = seeded
    changeset = draft(actor, {(PLACE, "Q1"): end(1920)})
    service.publish(changeset, actor=actor)

    inverse = service.revert(changeset, actor=actor)
    assert (inverse.status, inverse.origin, inverse.reverts) == ("draft", "revert", changeset)
    assert service.publish(inverse, actor=actor) == service.PublishedEditions(14, 60)

    assert RegionEdition.objects.get(number=14).content_id == r12.content_id
    assert GenreEdition.objects.get(number=60).content_id == g58.content_id


def test_revert_of_a_creation_retires_the_object(seeded, actor):
    created = draft(actor, {(PLACE, "Q3"): {"status": "active", "end": None}})
    service.publish(created, actor=actor)

    published = service.publish(service.revert(created, actor=actor), actor=actor)

    places = service.load_content(RegionEdition.objects.get(number=published.region))[PLACE]
    assert places["Q3"] == {
        "status": "retired",
        "replacedBy": None,
        "retirementReason": f"Revert of changeset {created.uuid}",
        "end": None,
    }
    assert Revision.objects.get(changeset=created).before is None
    assert Revision.objects.filter(changeset=created, before__isnull=True).exists()


def test_revert_conflicts_once_the_object_changed_again(seeded, actor):
    changeset = draft(actor, {(PLACE, "Q1"): end(1920)})
    service.publish(changeset, actor=actor)
    inverse = service.revert(changeset, actor=actor)
    publish(actor, {(PLACE, "Q1"): end(1930)})

    with pytest.raises(EditionConflict):
        service.publish(inverse, actor=actor)


def test_region_change_leaves_pipeline_owned_genres(db, fake_domains, actor):
    fakes.seed(genres="pipeline")

    assert publish(actor, {(PLACE, "Q1"): end(1920)}) == service.PublishedEditions(13, None)
    assert ReferenceState.objects.get(pk=1).current_genre_id == 58


@pytest.mark.parametrize("owner,origin", [("pipeline", "manual"), ("grow", "import")])
def test_wrong_owner_is_refused(db, fake_domains, actor, owner, origin):
    fakes.seed(places=owner)
    changeset = draft(actor, {(PLACE, "Q1"): end(1920)}, origin=origin)

    for call in (lambda: service.preview(changeset), lambda: service.publish(changeset, actor=actor)):
        with pytest.raises(ReferenceRefused) as error:
            call()
        assert error.value.code == "domain_not_owned"
    assert counts() == (1, 1)


def test_projection_failure_rolls_everything_back(db, monkeypatch, actor):
    def fail(before, after, touched):
        raise RuntimeError("projection")

    fakes.register(monkeypatch, project=fail)
    fakes.seed()
    changeset = draft(actor, {(PLACE, "Q1"): end(1920)})

    with pytest.raises(RuntimeError):
        service.publish(changeset, actor=actor)

    assert counts() == (1, 1)
    assert ReferenceState.objects.get(pk=1).current_region_id == 12
    changeset.refresh_from_db()
    assert changeset.status == Changeset.Status.DRAFT


def test_import_seeds_the_first_editions(db, fake_domains, actor):
    for domain in ("places", "genres"):
        service.ReferenceOwnership.objects.update_or_create(domain=domain, defaults={"owner": "pipeline"})
    ReferenceState.objects.get_or_create(pk=1)

    genres_only = service.create_changeset(author=None, reason="seed", changes={(GENRE, "g1"): G1}, origin="import")
    with pytest.raises(ReferenceRefused) as error:
        service.publish(genres_only, actor=None)
    assert error.value.code == "region_edition_missing"

    both = service.create_changeset(
        author=None, reason="seed", changes={(PLACE, "Q1"): Q1, (GENRE, "g1"): G1}, origin="import"
    )
    assert service.publish(both, actor=None) == service.PublishedEditions(1, 1)

    with pytest.raises(ReferenceRefused) as error:
        service.revert(both, actor=actor)
    assert error.value.code == "import_not_revertible"


def test_manual_change_needs_a_seeded_reference(db, fake_domains, actor):
    service.ReferenceOwnership.objects.update_or_create(domain="places", defaults={"owner": "grow"})
    ReferenceState.objects.get_or_create(pk=1)
    changeset = draft(actor, {(PLACE, "Q1"): Q1})

    with pytest.raises(ReferenceRefused) as error:
        service.publish(changeset, actor=actor)
    assert error.value.code == "reference_not_seeded"


@pytest.mark.parametrize(
    "changes,code",
    [
        ({}, "empty_changeset"),
        ({(PLACE, "Q1"): Q1}, "empty_changeset"),
        ({("unknown", "Q1"): Q1}, "unknown_object_type"),
        ({(PLACE, "Q1"): {"end": 1920}}, "invalid_value"),
        ({(PLACE, "Q1"): {"status": "retired"}}, "invalid_value"),
        ({(PLACE, "Q1"): {"status": "active", "replacedBy": None}}, "invalid_value"),
        ({(PLACE, "Q1"): {**Q1, "retirementReason": "withdrawn"}}, "invalid_value"),
        ({(PLACE, "Q1"): {"status": "retired", "replacedBy": None}}, "invalid_value"),
        ({(PLACE, "Q1"): {"status": "retired", "replacedBy": None, "retirementReason": "  "}}, "invalid_value"),
        ({(PLACE, "Q1"): {"status": "retired", "replacedBy": None, "retirementReason": 4}}, "invalid_value"),
        ({(PLACE, "Q1"): {"status": "retired", "replacedBy": 4, "retirementReason": "withdrawn"}}, "invalid_value"),
        ({(PLACE, "Q1"): {"status": "active", "lat": 1.5}}, "invalid_value"),
    ],
)
def test_invalid_changesets_are_not_created(seeded, actor, changes, code):
    with pytest.raises(ReferenceRefused) as error:
        draft(actor, changes)
    assert error.value.code == code
    assert Changeset.objects.filter(status="draft").count() == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"changes": {(PLACE, ""): Q1}},
        {"changes": {(PLACE, "Q" * 256): Q1}},
        {"changes": {(PLACE, "Q\x00"): Q1}},
        {"changes": {(PLACE, "Q1"): {**Q1, "name": "a\x00"}}},
        {"changes": {(PLACE, "Q1"): {**Q1, "name": "\ud800"}}},
        {"reason": ""},
        {"origin": "revert"},
    ],
)
def test_unstorable_input_is_refused(seeded, actor, kwargs):
    arguments = {"author": actor, "reason": "review", "changes": {(PLACE, "Q1"): end(1920)}, **kwargs}

    with pytest.raises(ReferenceRefused) as error:
        service.create_changeset(**arguments)
    assert error.value.code == "invalid_value"


def test_an_abandoned_changeset_is_closed(seeded, actor):
    changeset = draft(actor, {(PLACE, "Q1"): end(1920)})
    changeset.status = Changeset.Status.ABANDONED
    changeset.save(update_fields=["status"])

    for call, code in (
        (lambda: service.preview(changeset), "changeset_not_draft"),
        (lambda: service.publish(changeset, actor=actor), "changeset_not_draft"),
        (lambda: service.revert(changeset, actor=actor), "changeset_not_published"),
    ):
        with pytest.raises(ReferenceRefused) as error:
            call()
        assert error.value.code == code


def test_a_changeset_is_published_once(seeded, actor):
    changeset = draft(actor, {(PLACE, "Q1"): end(1920)})
    with pytest.raises(ReferenceRefused) as error:
        service.revert(changeset, actor=actor)
    assert error.value.code == "changeset_not_published"
    service.publish(changeset, actor=actor)

    with pytest.raises(ReferenceRefused) as error:
        service.publish(changeset, actor=actor)
    assert error.value.code == "changeset_not_draft"


def test_production_registry_holds_the_places(db, actor):
    with pytest.raises(ReferenceRefused) as error:
        draft(actor, {("fake_place", "Q1"): Q1})
    assert error.value.code == "unknown_object_type"
    assert domains.DOMAINS == (domains.PLACES,)
    assert domains.RULES_VERSIONS == {domains.EditionKind.REGION: "places-3"}
    assert set(domains.LICENSES) == {domains.EditionKind.REGION}
