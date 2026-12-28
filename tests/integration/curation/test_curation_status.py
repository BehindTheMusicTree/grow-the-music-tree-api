from datetime import datetime, timedelta

from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from grow.model.curation.CurationExport import CurationExport
from grow.model.curation.CurationSyncState import CurationSyncState
from tests.utils.AppTestCase import AppTestCase
from tests.utils.curation_export import apply_export, export_curation

MB_ID = "11111111-1111-4111-8111-111111111111"
ITEM = {"item_id": "Q999999991", "reason": "testing"}


class TestCurationStatus(AppTestCase):
    def setUp(self):
        super().setUp()
        self.pipeline = APIClient()
        self.pipeline.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)

    def _status(self) -> dict:
        response = self.api_client.get(path=reverse("curation-status"))
        assert response.status_code == status.HTTP_200_OK
        return response.json()

    def _edit(self, row: dict) -> None:
        response = self.api_client.post(
            path=reverse("curation-entries", kwargs={"list_name": "theme_genres"}), data={"row": row}, format="json"
        )
        assert response.status_code == status.HTTP_201_CREATED, response.content

    def _pipeline_run(self) -> None:
        apply_export(export_curation(self.pipeline))

    def test_edits_pending_until_pipeline_applies_export(self):
        self._edit(ITEM)
        assert self._status() == {"appliedExportOn": None, "pendingCount": 1}

        self._pipeline_run()
        state = CurationSyncState.load()
        assert state.applied_export_on == CurationExport.objects.get().exported_on
        assert self._status()["pendingCount"] == 0

        self._edit({**ITEM, "item_id": "Q999999992"})
        assert self._status()["pendingCount"] == 1

    def test_essential_songs_edit_then_not_pending(self):
        genre = self.model_fixture_factory.create_genre("Rock", wikidata_id="Q999999991")
        self.model_fixture_factory.create_song("A", genre, musicbrainz_recording_id=MB_ID)
        row = {"item_id": "Q999999991", "musicbrainz_recording_id": MB_ID, "position": "1", "reason": "r"}

        response = self.api_client.post(
            path=reverse("curation-entries", kwargs={"list_name": "essential_songs"}), data={"row": row}, format="json"
        )

        assert response.status_code == status.HTTP_201_CREATED, response.content
        assert self._status()["pendingCount"] == 0
        self._edit({**ITEM, "item_id": "Q999999992"})
        assert self._status()["pendingCount"] == 1

    def test_admin_export_then_not_recorded(self):
        self.api_client.get(path=reverse("curation-export"))

        assert not CurationExport.objects.exists()

    def test_export_then_exported_on_recorded(self):
        exported_on = export_curation(self.pipeline)

        assert CurationExport.objects.get().exported_on == datetime.fromisoformat(exported_on)

    def test_older_gold_import_then_later_edits_stay_pending(self):
        gold_exported_on = export_curation(self.pipeline)
        self._edit(ITEM)
        export_curation(self.pipeline)

        apply_export(gold_exported_on)

        assert CurationSyncState.load().applied_export_on == datetime.fromisoformat(gold_exported_on)
        assert self._status()["pendingCount"] == 1
