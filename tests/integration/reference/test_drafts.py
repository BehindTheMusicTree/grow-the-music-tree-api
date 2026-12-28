import pytest

from grow.reference import service
from grow.reference.errors import EditionConflict, ReferenceRefused
from grow.reference.models import Changeset, GenreEdition, RegionEdition
from tests.integration.reference import fakes
from tests.integration.reference.fakes import G1, GENRE, PLACE, Q1, Q2

pytestmark = pytest.mark.django_db

R12 = service.Base(region=12, genre=58)
R13 = service.Base(region=13, genre=59)


def end(value):
    return {**Q1, "end": value}


def draft(actor, changes, **kwargs):
    return service.create_changeset(author=actor, reason="review", changes=changes, **kwargs)


def publish(actor, changes, **kwargs):
    changeset = draft(actor, changes, **kwargs)
    service.publish(changeset, actor=actor)
    return changeset


def sha256(changeset):
    return service.preview(changeset).content_sha256


def update(changeset, changes, *, base=R12, reason="again", expected=None):
    return service.update_changeset(
        changeset,
        reason=reason,
        changes=changes,
        base=base,
        expected_sha256=expected or service.revisions_sha256(changeset.revisions.all()),
    )


def refused(code, operation):
    with pytest.raises(ReferenceRefused) as error:
        operation()
    assert error.value.code == code


def test_an_old_base_keeps_the_later_change_as_a_conflict(seeded, actor):
    publish(actor, {(PLACE, "Q1"): end(1920)})

    changeset = draft(actor, {(PLACE, "Q1"): end(1921)}, base=R12)

    assert (changeset.base_region_edition_id, changeset.base_genre_edition_id) == (12, 58)
    assert service.preview(changeset).conflicts == [
        service.Conflict(PLACE, "Q1", base=Q1, current=end(1920), proposed=end(1921))
    ]


def test_drafting_and_editing_never_read_the_whole_edition(seeded, actor, monkeypatch):
    publish(actor, {(PLACE, "Q1"): end(1920)})

    def whole_edition(edition):
        raise AssertionError("a draft read the whole edition")

    monkeypatch.setattr(service, "load_content", whole_edition)
    created = draft(actor, {(PLACE, "Q1"): end(1921), (PLACE, "Q9"): Q1}, base=R12)
    update(created, {(PLACE, "Q2"): {**Q2, "end": 1922}, (GENRE, "g1"): {**G1, "name": "renamed"}})

    revisions = {(r.object_type, r.object_id): r.before for r in created.revisions.all()}
    assert revisions == {(PLACE, "Q2"): Q2, (GENRE, "g1"): G1}


def test_a_draft_keeps_the_historic_value_and_none_for_an_absent_object(seeded, actor):
    publish(actor, {(PLACE, "Q1"): end(1920)})

    created = draft(actor, {(PLACE, "Q1"): end(1921), (PLACE, "Q9"): Q1}, base=R12)

    assert {r.object_id: r.before for r in created.revisions.all()} == {"Q1": Q1, "Q9": None}


@pytest.mark.parametrize("base", [service.Base(region=99, genre=58), service.Base(region=12, genre=99)])
def test_an_unknown_base_edition_is_refused(seeded, actor, base):
    refused("unknown_base_edition", lambda: draft(actor, {(PLACE, "Q1"): end(1920)}, base=base))


def test_an_update_replaces_the_draft_and_rebases_it(seeded, actor):
    changeset = draft(actor, {(PLACE, "Q1"): end(1921)})
    publish(actor, {(PLACE, "Q1"): end(1920)})

    updated = update(changeset, {(PLACE, "Q1"): end(1921)}, base=R13)

    assert (updated.reason, updated.base_region_edition_id, updated.base_genre_edition_id) == ("again", 13, 59)
    assert list(updated.revisions.values_list("before", flat=True)) == [end(1920)]
    assert service.publish(updated, actor=actor) == service.PublishedEditions(14, 60)


def test_an_update_needs_the_content_it_was_read_from(seeded, actor):
    changeset = draft(actor, {(PLACE, "Q1"): end(1920)})
    read = sha256(changeset)
    update(changeset, {(PLACE, "Q1"): end(1921)})

    refused("changeset_changed", lambda: update(changeset, {(PLACE, "Q1"): end(1922)}, expected=read))
    assert changeset.revisions.get().after == end(1921)


def test_publish_needs_the_previewed_content(seeded, actor):
    changeset = draft(actor, {(PLACE, "Q1"): end(1920)})
    previewed = sha256(changeset)
    update(changeset, {(PLACE, "Q1"): end(1921)})

    refused("changeset_changed", lambda: service.publish(changeset, actor=actor, expected_sha256=previewed))
    assert RegionEdition.objects.count() == 1
    service.publish(changeset, actor=actor, expected_sha256=sha256(changeset))
    assert RegionEdition.objects.count() == 2


def test_the_content_digest_ignores_order_and_reason(seeded, actor):
    changes = {(PLACE, "Q2"): {**Q2, "end": 1}, (PLACE, "Q1"): end(1920)}
    changeset = draft(actor, changes)

    assert sha256(changeset) == sha256(draft(actor, dict(reversed(changes.items()))))


def test_abandon_closes_a_draft(seeded, actor):
    changeset = draft(actor, {(PLACE, "Q1"): end(1920)})
    read = sha256(changeset)

    assert service.abandon(changeset).status == Changeset.Status.ABANDONED

    for operation in (
        lambda: service.abandon(changeset),
        lambda: service.publish(changeset, actor=actor),
        lambda: update(changeset, {(PLACE, "Q1"): end(1921)}, expected=read),
    ):
        refused("changeset_not_draft", operation)


def test_revert_is_based_on_the_editions_of_the_reverted_changeset(seeded, actor):
    first = publish(actor, {(PLACE, "Q1"): end(1920)})
    publish(actor, {(PLACE, "Q1"): end(1921)})

    revert = service.revert(first, actor=actor)
    base = service.Base(revert.base_region_edition_id, revert.base_genre_edition_id)
    assert base == R13
    update(revert, {(PLACE, "Q1"): Q1}, base=base)

    with pytest.raises(EditionConflict):
        service.publish(revert, actor=actor)


def test_revert_of_a_genre_change_keeps_the_region_base(seeded, actor):
    changeset = publish(actor, {(GENRE, "g1"): {**G1, "places": ["Q2"]}})

    revert = service.revert(changeset, actor=actor)

    assert (revert.base_region_edition_id, revert.base_genre_edition_id) == (12, 59)


def test_editions_record_their_licenses(seeded, actor):
    publish(actor, {(PLACE, "Q1"): end(1920)})

    assert RegionEdition.objects.get(number=13).licenses == fakes.REGION_LICENSES
    assert GenreEdition.objects.get(number=59).licenses == fakes.GENRE_LICENSES
