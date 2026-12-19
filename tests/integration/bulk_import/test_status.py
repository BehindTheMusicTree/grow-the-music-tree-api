from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.urls import reverse
from django.utils import timezone
from django_q.models import Task
from rest_framework.test import APIClient

from grow.bulk_import.BulkImportRun import GENRE_GRAPH_KIND, BulkImportRun
from grow.bulk_import.ImportAttempt import ImportAttempt, ImportReceipt
from grow.bulk_import.lifecycle import queue_attempt
from grow.bulk_import.status import reconcile
from grow.workload.consumer import _execute
from grow.workload.WorkerJob import WorkerJob
from tests.utils.AppTestCase import AppTestCase

PREFIX = reverse("song-list") + "songs/"


class TestProgressStatus(AppTestCase):
    def setUp(self):
        super().setUp()
        self.run = BulkImportRun.objects.create(kind="songs")
        self.attempt = queue_attempt(self.run)
        self.path = f"{PREFIX}import/{self.attempt.task_id}/status/"

    def test_admin_gets_camel_case_diagnostic_without_sql(self):
        response = self.api_client.get(self.path)
        data = response.json()
        assert data["status"] == "pending"
        assert data["progress"]["runId"] == self.run.pk
        assert data["progress"]["queuedAt"]
        assert data["progress"]["sql"] == {"availability": "unavailable"}
        assert "query" not in response.content.decode().lower()

    def test_public_gets_no_progress_and_cannot_trigger_recovery(self):
        with patch("grow.view.viewset.mixin.BulkImportRunMixin.reconcile") as recover:
            response = APIClient().get(self.path)
        assert response.json() == {"status": "pending"}
        recover.assert_not_called()

    def test_other_kind_cannot_read_attempt(self):
        self.attempt.kind = "artists"
        self.attempt.save()
        assert self.api_client.get(self.path).json() == {"status": "pending"}

    def test_terminal_attempt_survives_missing_django_q_result(self):
        ImportAttempt.objects.filter(pk=self.attempt.pk).update(state="succeeded", result={"imported": 2})
        response = self.api_client.get(self.path).json()
        assert response["status"] == "success"
        assert response["result"] == {"imported": 2}
        assert not Task.objects.exists()

    def test_failed_post_commit_attempt_exposes_data_applied(self):
        ImportAttempt.objects.filter(pk=self.attempt.pk).update(
            state="failed", data_applied=True, error="cleanup failed"
        )
        response = self.api_client.get(self.path).json()
        assert response["status"] == "failed"
        assert response["progress"]["dataApplied"]
        assert response["error"] == "cleanup failed"

    def test_postgres_acceptance_does_not_depend_on_redis(self):
        with (
            self.settings(GROW_BACKGROUND_BACKEND="postgres"),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.require_committable_run"),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.require_reviewed_contract"),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.async_task", side_effect=RuntimeError("broker down")),
        ):
            response = self.api_client.post(f"{PREFIX}import-runs/{self.run.pk}/commit/")
        assert response.status_code == 202
        assert response.json()["taskId"] == self.attempt.task_id
        self.run.refresh_from_db()
        assert self.run.committed_on is not None
        assert self.run.actor_id == self.api_client.admin.pk
        attempt = ImportAttempt.objects.filter(run_id=self.run.pk).latest("attempt")
        assert attempt.actor_id == self.api_client.admin.pk
        assert attempt.state == ImportAttempt.State.QUEUED
        assert WorkerJob.objects.get(import_attempt=attempt).state == WorkerJob.State.PENDING

    def test_admin_commit_dispatches_without_catalogue_owner(self):
        with (
            self.settings(GROW_BACKGROUND_BACKEND="postgres"),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.require_committable_run"),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.require_reviewed_contract"),
        ):
            assert self.api_client.post(f"{PREFIX}import-runs/{self.run.pk}/commit/").status_code == 202
        job = WorkerJob.objects.get(import_attempt__run_id=self.run.pk)
        handler = MagicMock(return_value={})
        with patch("grow.workload.consumer.import_handlers", return_value={"songs": handler}):
            _execute(job)
        handler.assert_called_once_with(self.run.pk, None, False, attempt_id=job.import_attempt_id)

    def test_postgres_acceptance_rolls_back_if_job_cannot_be_saved(self):
        with (
            self.settings(GROW_BACKGROUND_BACKEND="postgres"),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.require_committable_run"),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.require_reviewed_contract"),
            patch("grow.bulk_import.lifecycle.WorkerJob.objects.create", side_effect=RuntimeError("write failed")),
        ):
            response = self.api_client.post(f"{PREFIX}import-runs/{self.run.pk}/commit/")
        assert response.status_code == 500
        self.run.refresh_from_db()
        assert self.run.committed_on is None
        assert ImportAttempt.objects.filter(run_id=self.run.pk).count() == 1

    def test_enqueue_failure_is_durable(self):
        with (
            patch("grow.view.viewset.mixin.BulkImportRunMixin.require_committable_run"),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.require_reviewed_contract"),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.async_task", side_effect=RuntimeError("broker down")),
        ):
            response = self.api_client.post(f"{PREFIX}import-runs/{self.run.pk}/commit/")
        assert response.status_code == 500
        attempt = ImportAttempt.objects.filter(run_id=self.run.pk).latest("attempt")
        assert attempt.state == "failed"
        assert "enqueue" in attempt.error

    def test_recovery_enqueue_failure_is_durable(self):
        retry = queue_attempt(self.run)
        with (
            patch("grow.view.viewset.mixin.BulkImportRunMixin.reconcile", return_value=retry),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.async_task", side_effect=RuntimeError("broker down")),
        ):
            response = self.api_client.get(self.path)
        assert response.status_code == 500
        retry.refresh_from_db()
        assert retry.state == "failed"
        assert retry.finished_at is not None
        assert "enqueue" in retry.error
        assert self.api_client.get(self.path).json()["status"] == "failed"

    def test_enqueue_ack_loss_does_not_fail_a_claimed_attempt(self):
        def claim_then_lose_ack(*args, attempt_id, **kwargs):
            ImportAttempt.objects.filter(pk=attempt_id).update(state=ImportAttempt.State.RUNNING)
            raise RuntimeError("broker acknowledgement lost")

        with (
            patch("grow.view.viewset.mixin.BulkImportRunMixin.require_committable_run"),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.require_reviewed_contract"),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.async_task", side_effect=claim_then_lose_ack),
        ):
            response = self.api_client.post(f"{PREFIX}import-runs/{self.run.pk}/commit/")
        assert response.status_code == 500
        attempt = ImportAttempt.objects.filter(run_id=self.run.pk).latest("attempt")
        assert attempt.state == ImportAttempt.State.RUNNING
        assert attempt.finished_at is None

    def test_legacy_recovery_enqueue_failure_is_durable(self):
        ImportAttempt.objects.all().delete()
        with (
            patch("grow.view.viewset.mixin.BulkImportRunMixin.claim_lost_merge", return_value=self.run),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.async_task", side_effect=RuntimeError("broker down")),
        ):
            response = self.api_client.get(self.path)
        assert response.status_code == 500
        attempt = ImportAttempt.objects.get(run_id=self.run.pk)
        assert attempt.state == "failed"
        assert self.api_client.get(self.path).json()["status"] == "failed"


class TestWorkerAbsence(AppTestCase):
    def setUp(self):
        super().setUp()
        self.run = BulkImportRun.objects.create(kind="songs")
        self.attempt = queue_attempt(self.run)
        self.path = f"{PREFIX}import/{self.attempt.task_id}/status/"

    def test_absent_worker_is_recorded_and_attempt_stays_pending(self):
        with patch("grow.bulk_import.status.Stat.get_all", return_value=[]):
            data = self.api_client.get(self.path).json()
        assert data["status"] == "pending"
        assert data["progress"]["workerAbsentSince"]

    def test_absence_past_grace_fails_the_attempt_without_enqueue(self):
        ImportAttempt.objects.filter(pk=self.attempt.pk).update(
            worker_absent_since=timezone.now() - timedelta(seconds=601)
        )
        with (
            patch("grow.bulk_import.status.Stat.get_all", return_value=[]),
            patch("grow.view.viewset.mixin.BulkImportRunMixin.async_task") as enqueue,
        ):
            data = self.api_client.get(self.path).json()
        assert data["status"] == "failed"
        assert "No import worker" in data["error"]
        enqueue.assert_not_called()
        self.attempt.refresh_from_db()
        assert self.attempt.state == "failed"
        assert self.attempt.finished_at is not None

    def test_returning_worker_clears_the_absence(self):
        ImportAttempt.objects.filter(pk=self.attempt.pk).update(
            worker_absent_since=timezone.now() - timedelta(seconds=300)
        )
        data = self.api_client.get(self.path).json()
        assert data["status"] == "pending"
        assert data["progress"]["workerAbsentSince"] is None

    def test_public_status_does_not_look_for_a_worker(self):
        with patch("grow.bulk_import.status.Stat.get_all") as get_all:
            APIClient().get(self.path)
        get_all.assert_not_called()

    def test_attempt_with_committed_data_is_never_abandoned(self):
        ImportReceipt.objects.create(run_id=self.run.pk, result={})
        ImportAttempt.objects.filter(pk=self.attempt.pk).update(
            worker_absent_since=timezone.now() - timedelta(seconds=601)
        )
        with patch("grow.bulk_import.status.Stat.get_all", return_value=[]):
            self.api_client.get(self.path)
        self.attempt.refresh_from_db()
        assert self.attempt.state == "queued"

    def test_unreachable_redis_neither_fails_the_read_nor_abandons(self):
        ImportAttempt.objects.filter(pk=self.attempt.pk).update(
            worker_absent_since=timezone.now() - timedelta(seconds=601)
        )
        with patch("grow.bulk_import.status.Stat.get_all", side_effect=ConnectionError("redis down")):
            response = self.api_client.get(self.path)
        assert response.status_code == 200
        self.attempt.refresh_from_db()
        assert self.attempt.state == "queued"

    def test_abandoned_graph_import_frees_the_single_run_slot(self):
        run = BulkImportRun.objects.create(kind=GENRE_GRAPH_KIND, committed_on=timezone.now())
        attempt = queue_attempt(run)
        ImportAttempt.objects.filter(pk=attempt.pk).update(worker_absent_since=timezone.now() - timedelta(seconds=601))
        attempt.refresh_from_db()
        with patch("grow.bulk_import.status.Stat.get_all", return_value=[]):
            assert reconcile(attempt) is None
        attempt.refresh_from_db()
        assert attempt.state == "failed"
        assert not BulkImportRun.objects.filter(pk=run.pk).exists()
