import json
import re
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.db import connection, connections
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient
from the_music_tree_genre_graph import GraphValidationError
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType
from the_music_tree_genre_kit.genre_graph.models import GenreGraphAttribution, GenreGraphDataset

from grow.artist_selection_counts.projection import rebuild as rebuild_artist_selection_counts
from grow.artist_selection_counts.verification import check as check_artist_selection_counts
from grow.authentication.ApiKeyAuthentication import PipelineUser
from grow.authentication.Principal import Principal
from grow.bulk_import.analyze import tables
from grow.bulk_import.BulkImportRun import GENRE_GRAPH_KIND, BulkImportRun
from grow.bulk_import.ImportAttempt import ImportAttempt, ImportReceipt
from grow.bulk_import.lifecycle import queue_attempt
from grow.genre_graph.bulk_import.GenreGraphImportPayload import GenreGraphImportPayload
from grow.genre_graph.bulk_import.merge import (
    GRAPH_REVISION_MODELS,
    SONG_PROJECTION_MODELS,
    merge_reference_graph_import_run,
)
from grow.genre_graph.models import GenreGraphImport
from grow.genre_graph.service import set_song_genre
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.import_run.ImportRun import ImportRun
from grow.model.pipeline_run.PipelineRunRequest import PipelineRunRequest
from grow.model.song.Song import Song
from grow.workload.consumer import WORKER_LOCK, consume_once, try_lock
from grow.workload.WorkerJob import WorkerJob
from tests.integration.criteria.test_reference_graph import _retirement, _without_identity
from tests.utils.curation_export import record_graph_export
from tests.utils.ModelFixtureFactory import ModelFixtureFactory

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def reference_configuration(db):
    CriteriaType.objects.get_or_create(pk=0, defaults={"label": "genre"})
    GenreTreeVersion.objects.get_or_create(pk=1, defaults={"token": uuid4(), "closure_token": uuid4()})


@pytest.fixture
def payload():
    path = Path(__file__).parents[2] / "fixtures/genre_graph/regional-v6.json"
    payload = json.loads(path.read_text())
    record_graph_export(payload)
    return payload


def client(role):
    api = APIClient()
    api.force_authenticate(user=PipelineUser(), token=Principal(role=role, email=None, sub=None))
    return api


def body(payload, revision=None, mapping=None, retirements=None):
    request = {
        "graph": payload,
        "mapping": mapping if mapping is not None else {node["id"]: None for node in payload["nodes"]},
        "expectedRevision": revision,
    }
    if retirements is not None:
        request["retirements"] = retirements
    return request


def runs_url():
    return reverse("reference-graph-import-runs")


def status_of(api, task_id):
    return api.get(reverse("genre-list") + f"graph/import/{task_id}/status/").json()


def test_graph_import_rejects_an_artists_recovery_request(payload):
    source = PipelineRunRequest.objects.create(kind="sync", status="failed")
    recovery = PipelineRunRequest.objects.create(kind="sync_artists", status="running", source_run=source)
    response = client("pipeline").post(
        runs_url(), body(payload), format="json", HTTP_X_PIPELINE_RUN_REQUEST=str(recovery.uuid)
    )
    assert response.status_code == status.HTTP_409_CONFLICT, response.content
    assert not BulkImportRun.objects.filter(kind=GENRE_GRAPH_KIND).exists()


@pytest.mark.parametrize("published", [False, True])
def test_public_revision_reads_only_the_graph_token(payload, published):
    revision = None
    if published:
        response = client("pipeline").post(runs_url(), body(payload), format="json")
        assert response.status_code == status.HTTP_202_ACCEPTED
        polled = status_of(client("pipeline"), response.json()["taskId"])
        assert polled["status"] == "success"
        revision = polled["result"]["revision"]

    with CaptureQueriesContext(connection) as queries:
        response = APIClient().get(reverse("reference-graph-revision"))

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"revision": revision}
    assert response["Cache-Control"] == "no-store"
    assert len(queries) == 1
    columns, source = queries[0]["sql"].split(" FROM ", 1)
    assert source.startswith(f'"{GenreGraphDataset._meta.db_table}"')
    assert columns.removesuffix(' AS "revision"') == f'SELECT "{GenreGraphDataset._meta.db_table}"."revision"'


def test_bootstrap_import_then_success_with_both_revisions(payload):
    song = ModelFixtureFactory(None).create_song("Unassigned", None)

    response = client("pipeline").post(runs_url(), body(payload), format="json")

    assert response.status_code == status.HTTP_202_ACCEPTED, response.content
    polled = status_of(client("pipeline"), response.json()["taskId"])
    assert polled["status"] == "success", polled
    dataset = GenreGraphDataset.objects.get(pk="grow")
    assert polled["result"] == {
        "revision": str(dataset.revision),
        "membershipRevision": str(dataset.membership_revision),
    }
    assert not GenreGraphAttribution.objects.filter(track_id=song.pk).exists()
    assert not BulkImportRun.objects.exists()
    assert not GenreGraphImportPayload.objects.exists()


def test_graph_body_over_20_mb_then_accepted(payload):
    # JSON allows trailing whitespace: the size of the body is what is under test.
    data = json.dumps(body(payload)) + " " * (21 * 1024 * 1024)

    response = client("pipeline").post(runs_url(), data, content_type="application/json")

    assert response.status_code == status.HTTP_202_ACCEPTED, response.content


def test_two_lineage_parents_then_import_fails_without_publication(payload):
    payload["relations"].append(
        {
            "childId": "LOCAL:roots",
            "parentId": "LOCAL:dub",
            "type": "classification",
            "provenance": {"decisionId": "extra-parent", "source": "test", "rationale": "second parent"},
        }
    )

    response = client("pipeline").post(runs_url(), body(payload), format="json")

    assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content
    assert "2 classification parents" in str(response.content)
    assert not GenreGraphImport.objects.exists()


def import_and_wait(api, payload, revision=None, mapping=None, retirements=None):
    response = api.post(runs_url(), body(payload, revision, mapping, retirements), format="json")
    assert response.status_code == status.HTTP_202_ACCEPTED, response.content
    polled = status_of(api, response.json()["taskId"])
    assert polled["status"] == "success", polled
    return polled["result"]["revision"]


def test_pipeline_import_then_freshness_run_and_unchanged_reimport_counts_every_node_skipped(payload):
    api = client("pipeline")
    nodes = len(payload["nodes"])

    revision = import_and_wait(api, payload)
    mapping = GenreGraphImport.objects.get(pk=revision).mapping
    response = api.post(runs_url(), body(payload, revision, mapping), format="json")
    assert response.status_code == status.HTTP_202_ACCEPTED, response.content
    assert status_of(api, response.json()["taskId"])["status"] == "success"

    runs = list(ImportRun.objects.order_by("imported_on", "pk").values_list("kind", "count", "skipped_count"))
    assert runs == [("genre_graph", nodes, None), ("genre_graph", nodes, nodes)]
    latest = APIClient()
    latest.force_authenticate(user=PipelineUser(), token=Principal(role="admin", email=None, sub=None))
    runs_latest = latest.get(reverse("import-runs-latest")).json()
    assert (runs_latest["genreGraph"]["count"], runs_latest["genreGraph"]["skippedCount"]) == (nodes, nodes)
    assert runs_latest["globalTree"] is None and runs_latest["regionalTree"] is None


def test_admin_import_then_no_freshness_run(payload):
    import_and_wait(client("admin"), payload)

    assert not ImportRun.objects.exists()


def test_permissions(payload):
    assert APIClient().post(runs_url(), body(payload), format="json").status_code == 401
    assert client("viewer").post(runs_url(), body(payload), format="json").status_code == 403
    assert client("curator").post(runs_url(), body(payload), format="json").status_code == 403


def test_stale_expected_revision_then_409_and_nothing_queued(payload):
    response = client("pipeline").post(runs_url(), body(payload, str(uuid4())), format="json")

    assert response.status_code == status.HTTP_409_CONFLICT
    assert not BulkImportRun.objects.exists()


def test_invalid_graph_then_400(payload):
    payload = {**payload, "nodes": "nope"}

    response = client("pipeline").post(runs_url(), body(payload, mapping={}), format="json")

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not BulkImportRun.objects.exists()


def test_second_post_while_one_is_queued_then_409(payload):
    with patch("grow.view.genre_graph.enqueue_merge"):
        first = client("pipeline").post(runs_url(), body(payload), format="json")
    assert first.status_code == status.HTTP_202_ACCEPTED

    second = client("pipeline").post(runs_url(), body(payload), format="json")

    assert second.status_code == status.HTTP_409_CONFLICT
    assert BulkImportRun.objects.filter(kind=GENRE_GRAPH_KIND).count() == 1


@pytest.mark.parametrize("applied", [False, True])
def test_retained_graph_run_blocks_new_submission(payload, settings, applied):
    settings.GROW_BACKGROUND_BACKEND = "postgres"
    api = client("pipeline")
    response = api.post(runs_url(), body(payload), format="json")
    assert response.status_code == status.HTTP_202_ACCEPTED
    attempt = ImportAttempt.objects.get(task_id=response.json()["taskId"])
    BulkImportRun.objects.filter(pk=attempt.run_id).update(committed_on=timezone.now() - timedelta(days=10))
    ImportAttempt.objects.filter(pk=attempt.pk).update(state=ImportAttempt.State.FAILED)
    WorkerJob.objects.filter(import_attempt=attempt).update(state=WorkerJob.State.FAILED)
    if applied:
        ImportReceipt.objects.create(run_id=attempt.run_id, result={})

    conflict = api.post(runs_url(), body(payload), format="json")
    assert conflict.status_code == status.HTTP_409_CONFLICT
    assert ("still needs cleanup" if applied else "discard_failed_import") in conflict.json()["detail"]
    assert GenreGraphImportPayload.objects.filter(run_id=attempt.run_id).exists()


def test_durable_worker_publishes_graph_without_django_q(payload, settings):
    settings.GROW_BACKGROUND_BACKEND = "postgres"
    api = client("pipeline")
    first = api.post(runs_url(), body(payload), format="json")
    assert first.status_code == status.HTTP_202_ACCEPTED
    task_id = first.json()["taskId"]
    with try_lock(WORKER_LOCK, 0) as held:
        assert held
        assert consume_once(lambda job: None)
    assert status_of(api, task_id)["status"] == "success"
    assert WorkerJob.objects.get(import_attempt__task_id=task_id).state == WorkerJob.State.SUCCEEDED


def test_concurrent_posts_queue_only_one_attempt(payload):
    barrier = Barrier(2)

    def submit():
        try:
            api = client("pipeline")
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout = '10s'")
            barrier.wait(timeout=10)
            return api.post(runs_url(), body(payload), format="json")
        finally:
            connections.close_all()

    with patch("grow.view.genre_graph.enqueue_merge") as enqueue, ThreadPoolExecutor(max_workers=2) as pool:
        responses = [pool.submit(submit) for _ in range(2)]
        results = [pending.result(timeout=20) for pending in responses]

    assert sorted(response.status_code for response in results) == [202, 409]
    assert BulkImportRun.objects.filter(kind=GENRE_GRAPH_KIND).count() == 1
    assert GenreGraphImportPayload.objects.count() == 1
    assert ImportAttempt.objects.filter(kind=GENRE_GRAPH_KIND).count() == 1
    enqueue.assert_called_once()


def test_revision_changed_between_post_and_merge_then_failed_with_conflict_and_cleaned_up(payload):
    api = client("pipeline")
    first = api.post(runs_url(), body(payload), format="json")
    assert status_of(api, first.json()["taskId"])["status"] == "success"
    revision = str(GenreGraphDataset.objects.get(pk="grow").revision)
    with patch("grow.view.genre_graph.enqueue_merge") as enqueue:
        queued = api.post(runs_url(), body(payload, revision), format="json")
    assert queued.status_code == status.HTTP_202_ACCEPTED
    GenreGraphDataset.objects.filter(pk="grow").update(revision=uuid4())
    run, attempt = enqueue.call_args.args[1:]

    with pytest.raises(Exception, match="revision changed"):
        enqueue.call_args.args[0](run.pk, run.actor_id, run.record, attempt_id=attempt.pk)

    failed = status_of(api, queued.json()["taskId"])
    assert failed["status"] == "failed"
    assert failed["error"].startswith("GraphRevisionConflict: Reference graph revision changed")
    assert not BulkImportRun.objects.exists()
    assert not GenreGraphImportPayload.objects.exists()


def test_genre_without_node_then_failed_with_its_name_and_uuid(payload):
    orphan = ModelFixtureFactory(None).create_genre("Orphan")
    api = client("pipeline")
    with patch("grow.view.genre_graph.enqueue_merge"):
        queued = api.post(runs_url(), body(payload), format="json")
    run = BulkImportRun.objects.get()
    attempt = ImportAttempt.objects.get()

    with pytest.raises(GraphValidationError):
        merge_reference_graph_import_run(run.pk, run.actor_id, run.record, attempt_id=attempt.pk)

    failed = status_of(api, queued.json()["taskId"])
    assert failed["status"] == "failed"
    assert failed["error"] == (
        "GraphValidationError: Genres without a node in the reference graph (1); "
        f"map or delete them: Orphan ({orphan.pk})"
    )
    assert not GenreGraphImport.objects.exists()


def test_unlisted_merge_error_then_failed_with_the_generic_message(payload):
    api = client("pipeline")
    with patch("grow.view.genre_graph.enqueue_merge"):
        response = api.post(runs_url(), body(payload), format="json")
    run = BulkImportRun.objects.get()
    attempt = ImportAttempt.objects.get()

    with (
        patch("grow.genre_graph.bulk_import.merge._merge", side_effect=RuntimeError("SELECT secret")),
        pytest.raises(RuntimeError),
    ):
        merge_reference_graph_import_run(run.pk, run.actor_id, run.record, attempt_id=attempt.pk)

    failed = status_of(api, response.json()["taskId"])
    assert failed["status"] == "failed"
    assert "secret" not in failed["error"]
    assert failed["error"].startswith("RuntimeError: import merge failed")


def test_tables_written_by_the_import_are_all_analyzed(payload):
    factory = ModelFixtureFactory(None)
    source = factory.create_genre("Existing genre")
    song = factory.create_song("Assigned", source)
    # A credited song makes the artist buckets depend on the attributions the retirement moves.
    song.artists.add(factory.create_artist("Credited"))
    rebuild_artist_selection_counts()
    api = client("pipeline")
    mapping = {node["id"]: None for node in payload["nodes"]}
    mapping["LOCAL:french-dub"] = str(source.pk)

    def publish(request):
        with patch("grow.view.genre_graph.enqueue_merge"):
            response = api.post(runs_url(), request, format="json")
        assert response.status_code == 202, response.content
        run = BulkImportRun.objects.get()
        assert GenreGraphImportPayload.objects.get(run_id=run.pk).payload == {
            "graph": request["graph"],
            "mapping": request["mapping"],
            "expected_revision": request["expectedRevision"],
            "retirements": request.get("retirements"),
        }
        attempt = ImportAttempt.objects.get(run_id=run.pk)
        with CaptureQueriesContext(connection) as queries:
            result = merge_reference_graph_import_run(run.pk, run.actor_id, run.record, attempt_id=attempt.pk)
        attempt.refresh_from_db()
        assert ImportReceipt.objects.get(pk=run.pk).result == result
        return result, {step["label"]: step for step in attempt.completed_steps}, [q["sql"] for q in queries]

    original, steps, sql = publish(body(payload, mapping=mapping))
    assert steps.keys() >= {"lock_graph_sources", "replace_graph", "publish_graph_revision", "analyze", "commit"}
    assert steps["materialize_song_genres"]["rowcount"] == 0

    pattern = re.compile(r'^\s*(?:INSERT INTO|UPDATE|DELETE FROM|TRUNCATE(?: TABLE)?)\s+(?:ONLY\s+)?"?(\w+)"?', re.I)
    written = {m.group(1) for query in sql if (m := pattern.match(query))}
    written = {
        t
        for t in written
        if not t.startswith(("grow_assignment_", "graph_assignment_changes_", "grow_genre_closure_stage_"))
    }
    # Telemetry and the merge's own bookkeeping are not catalogue data.
    written -= {
        "grow_import_attempt",
        "grow_import_receipt",
        "grow_import_part",
        "grow_bulk_import_run",
        "grow_bulk_import_deletion",
        "grow_import_run",
    }
    written -= {"grow_genre_graph_import_payload", "django_q_ormq", "django_q_task"}
    written.discard("grow_song")  # The bootstrap UPDATE changed zero rows.
    analyzed = [query.removeprefix("ANALYZE ").strip('"') for query in sql if query.startswith("ANALYZE ")]
    assert written <= set(analyzed)
    assert len(analyzed) == len(set(analyzed))

    mapping = GenreGraphImport.objects.get(pk=original["revision"]).mapping
    replay, steps, sql = publish(body(payload, original["revision"], mapping))
    assert replay == original
    assert "materialize_song_genres" not in steps
    assert not any(query.startswith("ANALYZE ") or "grow_song" in query for query in sql)
    assert GenreGraphImport.objects.count() == 1

    # A song's genre is its grow attribution: attribute it to the node that the retirement below removes.
    source.refresh_from_db()
    set_song_genre(
        song, source, provenance={"decisionId": "song-assigned", "source": "test", "rationale": "Synthetic."}
    )

    edited = deepcopy(payload)
    edited["nodes"][0]["name"] += " (updated)"
    updated, steps, sql = publish(body(edited, original["revision"], mapping))
    assert updated["revision"] != original["revision"]
    assert steps["materialize_song_genres"]["rowcount"] == 0
    assert not any("grow_song" in query or "grow_affected_song_" in query for query in sql)
    analyzed = {q.removeprefix("ANALYZE ").strip('"') for q in sql if q.startswith("ANALYZE ")}
    assert {
        table for table in analyzed if not table.startswith(("graph_access_stage_", "grow_genre_closure_stage_"))
    } == set(tables(GRAPH_REVISION_MODELS))

    empty = _without_identity(edited, "LOCAL:jamaican-dub")
    empty_mapping = {identity: pk for identity, pk in mapping.items() if identity != "LOCAL:jamaican-dub"}
    empty_decision = _retirement(None)
    empty_decision["provenance"]["decisionId"] = "retire-empty"
    updated, steps, sql = publish(
        body(empty, updated["revision"], empty_mapping, {"LOCAL:jamaican-dub": empty_decision})
    )
    assert steps["capture_retired_song_candidates"]["rowcount"] == steps["materialize_song_genres"]["rowcount"] == 0
    assert not any("FOR UPDATE OF t" in query for query in sql)
    assert not any(query.startswith("ANALYZE ") and "genregraphattribution" in query for query in sql)

    retired = body(_without_identity(empty, "LOCAL:french-dub"), updated["revision"], empty_mapping)
    del retired["mapping"]["LOCAL:french-dub"]
    retired["retirements"] = {"LOCAL:french-dub": _retirement(None)}
    _, steps, sql = publish(retired)
    assert steps["capture_retired_song_candidates"]["rowcount"] == 1
    retirement_queries = [q for q in sql if q.startswith('CREATE TEMPORARY TABLE "graph_retired_tracks_')]
    assert len(retirement_queries) == 1
    assert "a.dataset_id = 'grow'" in retirement_queries[0]
    assert "a.node_id = ANY(" in retirement_queries[0]
    assert steps["materialize_song_genres"]["rowcount"] == 1
    assert set(tables(SONG_PROJECTION_MODELS)) <= {
        q.removeprefix("ANALYZE ").strip('"') for q in sql if q.startswith("ANALYZE ")
    }
    assert Song.objects.get(pk=song.pk).membership_genre_id is None
    ok, report = check_artist_selection_counts()
    assert ok, report


def test_committed_graph_run_retries_cleanup_without_republication(payload):
    api = client("pipeline")
    with patch("grow.view.genre_graph.enqueue_merge"):
        response = api.post(runs_url(), body(payload), format="json")
    assert response.status_code == 202, response.content
    run = BulkImportRun.objects.get()
    attempt = ImportAttempt.objects.get()

    with (
        patch("grow.bulk_import.lifecycle._finalize", side_effect=RuntimeError("cleanup interrupted")),
        pytest.raises(RuntimeError, match="cleanup interrupted"),
    ):
        merge_reference_graph_import_run(run.pk, run.actor_id, run.record, attempt_id=attempt.pk)

    receipt = ImportReceipt.objects.get(pk=run.pk)
    assert receipt.result["revision"] == str(GenreGraphDataset.objects.get().revision)
    attempt.refresh_from_db()
    assert attempt.state == ImportAttempt.State.FAILED
    assert attempt.data_applied
    retry = queue_attempt(run)
    with patch("grow.genre_graph.bulk_import.merge._merge") as merge:
        result = merge_reference_graph_import_run(run.pk, run.actor_id, run.record, attempt_id=retry.pk)
    merge.assert_not_called()
    assert result == receipt.result
    assert GenreGraphImport.objects.count() == 1
    assert ImportRun.objects.filter(kind=ImportRun.Kind.GENRE_GRAPH).count() == 1
    assert not BulkImportRun.objects.exists()
    assert not GenreGraphImportPayload.objects.exists()


def test_stale_replay_of_the_applied_import_answers_current_revision_without_analyze(payload):
    api = client("pipeline")
    original = import_and_wait(api, payload)
    changed = _without_identity(payload, "LOCAL:french-dub")
    mapping = dict(GenreGraphImport.objects.get(pk=original).mapping)
    del mapping["LOCAL:french-dub"]
    retirements = {"LOCAL:french-dub": _retirement(None)}
    updated = import_and_wait(api, changed, original, mapping, retirements)

    with patch("grow.genre_graph.bulk_import.merge.analyze") as analyze:
        response = api.post(runs_url(), body(changed, original, mapping, retirements), format="json")
        assert response.status_code == status.HTTP_202_ACCEPTED, response.content
        replay = status_of(api, response.json()["taskId"])

    assert replay["status"] == "success", replay
    assert replay["result"]["revision"] == updated
    analyze.assert_not_called()
    assert ImportRun.objects.order_by("pk").last().skipped_count == len(changed["nodes"])


def test_receipt_of_a_pre_operation_retirement_keeps_its_shape_and_replays(payload):
    api = client("pipeline")
    original = import_and_wait(api, payload)
    changed = _without_identity(payload, "LOCAL:french-dub")
    mapping = dict(GenreGraphImport.objects.get(pk=original).mapping)
    del mapping["LOCAL:french-dub"]
    retirements = {"LOCAL:french-dub": _retirement(None)}
    updated = import_and_wait(api, changed, original, mapping, retirements)

    # Receipts written before explicit operations hold no `operation` key; a replay must keep matching them.
    assert GenreGraphImport.objects.get(pk=updated).retirements == retirements
    response = api.post(runs_url(), body(changed, original, mapping, retirements), format="json")
    assert response.status_code == status.HTTP_202_ACCEPTED, response.content
    assert status_of(api, response.json()["taskId"])["result"]["revision"] == updated


def test_stale_post_without_the_applied_retirements_or_changing_the_graph_is_409(payload):
    api = client("pipeline")
    original = import_and_wait(api, payload)
    changed = _without_identity(payload, "LOCAL:french-dub")
    mapping = dict(GenreGraphImport.objects.get(pk=original).mapping)
    del mapping["LOCAL:french-dub"]
    import_and_wait(api, changed, original, mapping, {"LOCAL:french-dub": _retirement(None)})
    runs = BulkImportRun.objects.count()

    without_retirements = api.post(runs_url(), body(changed, original, mapping), format="json")
    changed_graph = api.post(
        runs_url(), body(payload, original, dict(GenreGraphImport.objects.get(pk=original).mapping)), format="json"
    )

    assert without_retirements.status_code == status.HTTP_409_CONFLICT
    assert changed_graph.status_code == status.HTTP_409_CONFLICT
    assert BulkImportRun.objects.count() == runs
