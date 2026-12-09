import io
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from the_music_tree_genre_kit.genre_graph.models import GenreGraphDataset

from grow.bulk_import.BulkImportDeletion import BulkImportDeletion
from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.bulk_import.ImportAttempt import ImportAttempt
from grow.bulk_import.ImportPart import ImportPart
from grow.bulk_import.manifests import StagedPartsChanged, record_part
from grow.model.song.Song import Song
from grow.track.bulk_import.merge import merge_song_import_run
from grow.track.bulk_import.SongAssignmentStaging import SongAssignmentStaging
from grow.track.bulk_import.SongImportStaging import SongImportStaging
from tests.integration.track.song.test_song_import_runs import SONG, _gzip_ndjson
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_song_graph
from tests.utils.staging import ensure_staging_partitions

RUNS = reverse("song-list") + "songs/import-runs/"


class TestSemanticImportProtocol(AppTestCase):
    def setUp(self):
        super().setUp()
        genre = self.model_fixture_factory.create_genre("Graph genre")
        self.dataset = install_song_graph({genre: []})
        self.metadata = {
            "graph_revision": str(self.dataset.revision),
            "membership_revision": str(self.dataset.membership_revision),
            "expected_parts": {"songs": 1, "assignments": 1},
        }

    def test_public_camel_case_review_metadata_and_response(self):
        response = self.api_client.post(
            path=RUNS,
            data={
                "graphRevision": self.metadata["graph_revision"],
                "membershipRevision": self.metadata["membership_revision"],
                "expectedParts": self.metadata["expected_parts"],
            },
            format="json",
        )
        assert response.status_code == 201, response.data
        assert set(response.json()) == {"runId"}
        run = BulkImportRun.objects.get(pk=response.json()["runId"])
        assert str(run.graph_revision) == self.metadata["graph_revision"]
        assert str(run.membership_revision) == self.metadata["membership_revision"]
        assert run.expected_parts == self.metadata["expected_parts"]

    def test_stale_review_does_not_abandon_existing_upload(self):
        run = self.api_client.post(path=RUNS, data=self.metadata)
        assert run.status_code == 201
        response = self.api_client.post(path=RUNS, data={**self.metadata, "membership_revision": str(uuid4())})
        assert response.status_code == 409
        assert BulkImportRun.objects.count() == 1
        assert BulkImportRun.objects.get().pk == run.data["run_id"]

    def test_assignment_upload_receipts_completeness_reset_reupload_and_activation_guard(self):
        run_id = self.api_client.post(path=RUNS, data=self.metadata).data["run_id"]
        path = f"{RUNS}{run_id}/assignments/parts/0/"
        payload = _gzip_ndjson([{"musicbrainz_recording_id": SONG["musicbrainz_recording_id"], "assignments": {}}])
        response = self.api_client.put(path=path, data=payload, format=None, content_type="application/x-ndjson")
        assert response.status_code == 200
        assert ImportPart.objects.get(run_id=run_id, stream="assignments").row_count == 1
        commit = f"{RUNS}{run_id}/commit/"
        response = self.api_client.post(path=commit)
        assert response.status_code == 400
        assert "incomplete" in str(response.json())
        response = self.api_client.put(
            path=f"{RUNS}{run_id}/parts/0/",
            data=_gzip_ndjson([SONG]),
            format=None,
            content_type="application/x-ndjson",
        )
        assert response.status_code == 200
        SongAssignmentStaging.objects.filter(run_id=run_id).delete()
        response = self.api_client.post(path=commit)
        assert response.status_code == 400
        assert "lost or changed" in str(response.json())
        response = self.api_client.put(path=path, data=payload, format=None, content_type="application/x-ndjson")
        assert response.status_code == 200
        response = self.api_client.post(path=commit)
        assert response.status_code == 202
        assert not BulkImportRun.objects.filter(pk=run_id).exists()
        assert Song.objects.filter(musicbrainz_recording_id=SONG["musicbrainz_recording_id"]).exists()

    def test_commit_request_probes_staged_parts_without_counting_them(self):
        run_id = self.api_client.post(path=RUNS, data=self.metadata).data["run_id"]
        record_part(run=BulkImportRun.objects.get(pk=run_id), stream="songs", part=0, count=1, body=io.BytesIO(b"x"))
        record_part(
            run=BulkImportRun.objects.get(pk=run_id), stream="assignments", part=0, count=1, body=io.BytesIO(b"x")
        )
        ensure_staging_partitions(run_id)
        SongImportStaging.objects.create(
            run_id=run_id, part=0, musicbrainz_recording_id=SONG["musicbrainz_recording_id"], title="t", artist="a"
        )
        SongAssignmentStaging.objects.create(
            run_id=run_id, part=0, musicbrainz_recording_id=SONG["musicbrainz_recording_id"], assignments={}
        )
        with (
            patch("grow.view.viewset.mixin.BulkImportRunMixin.enqueue_merge"),
            CaptureQueriesContext(connection) as queries,
        ):
            response = self.api_client.post(path=f"{RUNS}{run_id}/commit/")
        assert response.status_code == 202, response.data
        staging = [q["sql"] for q in queries if "import_staging" in q["sql"] or "assignment_staging" in q["sql"]]
        assert staging
        assert not [sql for sql in staging if "COUNT(" in sql.upper() or "GROUP BY" in sql.upper()]

    def test_count_drift_is_accepted_at_commit_and_fails_in_the_worker(self):
        run_id = self.api_client.post(path=RUNS, data=self.metadata).data["run_id"]
        songs = [SONG, {**SONG, "musicbrainz_recording_id": str(uuid4())}]
        for stream, rows in (
            ("", songs),
            ("assignments/", [{"musicbrainz_recording_id": SONG["musicbrainz_recording_id"], "assignments": {}}]),
        ):
            response = self.api_client.put(
                path=f"{RUNS}{run_id}/{stream}parts/0/",
                data=_gzip_ndjson(rows),
                format=None,
                content_type="application/x-ndjson",
            )
            assert response.status_code == 200
        SongImportStaging.objects.filter(run_id=run_id).first().delete()
        with patch("grow.view.viewset.mixin.BulkImportRunMixin.enqueue_merge") as enqueue:
            response = self.api_client.post(path=f"{RUNS}{run_id}/commit/")
        assert response.status_code == 202, response.data
        run = BulkImportRun.objects.get(pk=run_id)
        attempt = ImportAttempt.objects.get(run_id=run_id)
        with pytest.raises(StagedPartsChanged):
            merge_song_import_run(run.pk, None, False, attempt.pk)
        enqueue.assert_called_once()
        status = self.api_client.get(reverse("song-list") + f"songs/import/{response.data['task_id']}/status/").json()
        assert status["status"] == "failed"
        assert "Staged parts were lost or changed" in status["error"]
        assert not BulkImportRun.objects.filter(pk=run_id).exists()

    def test_invalid_part_counts_fail_before_abandonment(self):
        for parts in ({"songs": 1}, {"songs": 0, "assignments": 0}, {"songs": True, "assignments": 1}):
            response = self.api_client.post(path=RUNS, data={**self.metadata, "expected_parts": parts})
            assert response.status_code == 400
        assert not BulkImportRun.objects.exists()

    def test_out_of_range_assignment_part_fails_before_reading_body(self):
        run_id = self.api_client.post(path=RUNS, data=self.metadata).data["run_id"]
        response = self.api_client.put(
            path=f"{RUNS}{run_id}/assignments/parts/1/",
            data=b"invalid gzip",
            format=None,
            content_type="application/x-ndjson",
        )
        assert response.status_code == 400
        assert "outside" in str(response.json())

    def test_partial_or_invalid_review_metadata_preserves_existing_run(self):
        run_id = self.api_client.post(path=RUNS, data=self.metadata).data["run_id"]
        for data in (
            {"graph_revision": self.metadata["graph_revision"]},
            {key: value for key, value in self.metadata.items() if key != "graph_revision"},
            {**self.metadata, "graph_revision": None},
            {**self.metadata, "membership_revision": "not-a-uuid"},
            {**self.metadata, "expected_parts": None},
            {**self.metadata, "expected_parts": {"songs": 1, "assignments": -1}},
        ):
            response = self.api_client.post(path=RUNS, data=data)
            assert response.status_code == 400, response.data
            assert list(BulkImportRun.objects.values_list("pk", flat=True)) == [run_id]

    def test_commit_rechecks_review_tokens_before_queueing(self):
        metadata = {**self.metadata, "mode": "delta", "expected_parts": {"songs": 0, "assignments": 0, "deletions": 0}}
        for field in ("revision", "membership_revision"):
            self.dataset.refresh_from_db()
            metadata.update(
                graph_revision=str(self.dataset.revision), membership_revision=str(self.dataset.membership_revision)
            )
            run_id = self.api_client.post(path=RUNS, data=metadata).data["run_id"]
            GenreGraphDataset.objects.filter(pk=self.dataset.pk).update(**{field: uuid4()})
            with patch("grow.view.viewset.mixin.BulkImportRunMixin.enqueue_merge") as enqueue:
                response = self.api_client.post(path=f"{RUNS}{run_id}/commit/")
            assert response.status_code == 409, response.data
            enqueue.assert_not_called()
            assert BulkImportRun.objects.get(pk=run_id).committed_on is None

    def test_delta_deletion_receipt_is_required_and_replaced(self):
        metadata = {**self.metadata, "mode": "delta", "expected_parts": {"songs": 0, "assignments": 0, "deletions": 1}}
        run_id = self.api_client.post(path=RUNS, data=metadata).data["run_id"]
        commit = f"{RUNS}{run_id}/commit/"
        response = self.api_client.post(path=commit)
        assert response.status_code == 400
        assert "incomplete" in str(response.json())
        for mbid in (uuid4(), uuid4()):
            response = self.api_client.put(
                path=f"{RUNS}{run_id}/deletions/",
                data=_gzip_ndjson([{"musicbrainz_recording_id": str(mbid)}]),
                format=None,
                content_type="application/x-ndjson",
            )
            assert response.status_code == 200, response.data
            assert list(BulkImportDeletion.objects.filter(run_id=run_id).values_list("musicbrainz_id", flat=True)) == [
                mbid
            ]
            assert ImportPart.objects.filter(run_id=run_id).count() == 1
        BulkImportDeletion.objects.filter(run_id=run_id).delete()
        response = self.api_client.post(path=commit)
        assert response.status_code == 400
        assert "lost or changed" in str(response.json())


class TestSemanticImportWithoutGraph(AppTestCase):
    def test_reviewed_import_requires_reference_graph(self):
        response = self.api_client.post(
            path=RUNS,
            data={
                "graph_revision": str(uuid4()),
                "membership_revision": str(uuid4()),
                "expected_parts": {"songs": 1, "assignments": 1},
            },
        )
        assert response.status_code == 400
        assert "Import the reference graph" in str(response.json())
        assert not BulkImportRun.objects.exists()
