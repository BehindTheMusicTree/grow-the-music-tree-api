from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from time import monotonic, sleep

import psycopg
import pytest
from django.db import IntegrityError, connection

from grow.curation.rows import WRITE_LOCK_ID
from grow.genre_music.source_gate import SOURCE_LOCK_KEY
from grow.reference import domains, seed, service
from grow.reference.errors import EditionConflict, ReferenceRefused
from grow.reference.models import RegionEdition
from tests.integration.criteria.catalogue.test_catalogue_projection_concurrency import in_connection
from tests.integration.reference import fakes
from tests.integration.reference.fakes import PLACE, Q1, Q2
from tests.integration.reference.test_seed import document

pytestmark = pytest.mark.django_db(transaction=True)


@contextmanager
def other_session():
    params = connection.settings_dict
    with psycopg.connect(
        host=params["HOST"],
        port=params["PORT"],
        dbname=params["NAME"],
        user=params["USER"],
        password=params["PASSWORD"],
    ) as session:
        yield session


def wait_for_blocked(session, count):
    deadline = monotonic() + 4
    query = "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
    while session.execute(query).fetchone()[0] < count:
        assert monotonic() < deadline, "publications never blocked"
        # pg_stat_activity is otherwise frozen for the rest of the session's transaction.
        session.execute("SELECT pg_stat_clear_snapshot()")
        sleep(0.02)


def draft(actor, place, value):
    return service.create_changeset(author=actor, reason="review", changes={(PLACE, place): value})


def publish_both(actor, first, second):
    """Both publications reach the lock before either can run."""

    def publish(changeset):
        try:
            return in_connection(lambda: service.publish(changeset, actor=actor))
        except (EditionConflict, ReferenceRefused) as error:
            return error

    with other_session() as holder, other_session() as observer, ThreadPoolExecutor(max_workers=2) as pool:
        holder.execute("SELECT 1 FROM grow_reference_state FOR UPDATE")
        futures = [pool.submit(publish, first), pool.submit(publish, second)]
        try:
            wait_for_blocked(observer, 2)
        finally:
            holder.rollback()
        return [future.result(timeout=30) for future in futures]


@pytest.fixture
def reference(actor, fake_domains):
    return fakes.seed()


def test_different_objects_get_consecutive_numbers(reference, actor):
    results = publish_both(actor, draft(actor, "Q1", {**Q1, "end": 1920}), draft(actor, "Q2", {**Q2, "end": 2000}))

    assert sorted(result.region for result in results) == [13, 14]
    places = service.load_content(RegionEdition.objects.get(number=14))[PLACE]
    assert (places["Q1"]["end"], places["Q2"]["end"]) == (1920, 2000)


def test_same_object_publishes_once(reference, actor):
    results = publish_both(actor, draft(actor, "Q1", {**Q1, "end": 1920}), draft(actor, "Q1", {**Q1, "end": 1921}))

    assert sorted(type(result).__name__ for result in results) == ["EditionConflict", "PublishedEditions"]
    assert RegionEdition.objects.count() == 2


def test_same_changeset_publishes_once(reference, actor):
    changeset = draft(actor, "Q1", {**Q1, "end": 1920})

    results = publish_both(actor, changeset, changeset)

    [refused] = [result for result in results if isinstance(result, ReferenceRefused)]
    assert refused.code == "changeset_not_draft"
    assert RegionEdition.objects.count() == 2


REVISION_WRITES = [
    "UPDATE grow_reference_revision SET object_id = 'Q9'",
    "DELETE FROM grow_reference_revision",
    "INSERT INTO grow_reference_revision (changeset_id, object_type, object_id, after) "
    "SELECT changeset_id, object_type, 'Q9', after FROM grow_reference_revision",
]


@pytest.mark.parametrize("statement", REVISION_WRITES)
def test_revision_write_waits_for_the_publication_then_is_refused(reference, actor, statement):
    changeset = draft(actor, "Q1", {**Q1, "end": 1920})

    def write():
        with connection.cursor() as cursor:
            cursor.execute(statement)

    with other_session() as publisher, other_session() as observer, ThreadPoolExecutor(max_workers=1) as pool:
        publisher.execute("UPDATE grow_reference_changeset SET status = 'published' WHERE uuid = %s", [changeset.pk])
        future = pool.submit(in_connection, write)
        try:
            wait_for_blocked(observer, 1)
        finally:
            publisher.commit()
        with pytest.raises(IntegrityError, match="immutable"):
            future.result(timeout=30)


def test_region_publication_does_not_wait_for_the_catalogue_gate(reference, actor):
    changeset = draft(actor, "Q1", {**Q1, "end": 1920})

    with other_session() as holder:
        holder.execute("SELECT pg_advisory_xact_lock(%s)", [SOURCE_LOCK_KEY])
        assert in_connection(lambda: service.publish(changeset, actor=actor)).region == 13


def test_gated_publication_waits_without_the_state_lock(actor, monkeypatch):
    fakes.register(monkeypatch, needs_gate=True)
    fakes.seed()
    changeset = draft(actor, "Q1", {**Q1, "end": 1920})

    with other_session() as holder, ThreadPoolExecutor(max_workers=1) as pool:
        holder.execute("SELECT pg_advisory_xact_lock(%s)", [SOURCE_LOCK_KEY])
        future = pool.submit(in_connection, lambda: service.publish(changeset, actor=actor))
        try:
            wait_for_blocked(holder, 1)
            holder.execute("SELECT 1 FROM grow_reference_state FOR UPDATE NOWAIT")
        finally:
            holder.rollback()
        assert future.result(timeout=30).region == 13


def test_a_seed_waits_for_the_state_lock_before_reading_the_current_places(reference, actor, monkeypatch):
    calls = []
    monkeypatch.setattr(service, "load_content", lambda edition: calls.append(edition) or {})
    monkeypatch.setattr(seed, "place_reference_errors", lambda document: [])
    monkeypatch.setattr(domains, "LICENSES", {domains.EditionKind.REGION: []})

    with other_session() as holder, other_session() as observer, ThreadPoolExecutor(max_workers=1) as pool:
        holder.execute("SELECT 1 FROM grow_reference_state FOR UPDATE")
        empty_document = {"places": {}, "credits": [], "runId": "r"}
        future = pool.submit(in_connection, lambda: seed.seed_places(empty_document, dry_run=False))
        wait_for_blocked(observer, 1)
        assert calls == []
        holder.commit()
        assert future.result(timeout=5).edition is None
    assert len(calls) == 1


def test_unchanged_redirects_do_not_wait_for_the_curation_lock(importer):
    value = document()
    decisions = {"Q1": {"replacedBy": "Q142", "reason": "merged", "operation": "merge"}}
    seed.seed_places(value, dry_run=False, decisions=decisions)
    value["places"]["Q142"]["label"] = "France (renamed)"

    with other_session() as holder, ThreadPoolExecutor(max_workers=1) as pool:
        holder.execute("SELECT pg_advisory_xact_lock(%s)", [WRITE_LOCK_ID])
        future = pool.submit(in_connection, lambda: seed.seed_places(value, dry_run=False))
        try:
            assert future.result(timeout=5).edition == 2
        finally:
            holder.rollback()
