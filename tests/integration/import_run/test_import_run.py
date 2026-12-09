from django.conf import settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient
from the_music_tree_genre_kit.serializer.model.criteria.input.tree_import.Fields import Fields

from grow.model.import_run.ImportRun import ImportRun
from tests.utils.AppTestCase import AppTestCase
from tests.utils.curation_export import export_curation


class TestImportRun(AppTestCase):
    def setUp(self):
        super().setUp()
        self.pipeline = APIClient()
        self.pipeline.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)

    def _runs(self) -> list[tuple[str, int, int | None]]:
        return list(ImportRun.objects.order_by("pk").values_list("kind", "count", "skipped_count"))

    def test_report_unresolved_genre_tags_then_201(self):
        response = self.pipeline.post(
            path=reverse("import-runs-unresolved-genre-tags"), data={"unresolvedGenreTagCount": 7}, format="json"
        )

        assert response.status_code == status.HTTP_201_CREATED
        body = response.json()
        assert {k: body[k] for k in ("kind", "count", "skippedCount")} == {
            "kind": "unresolved_genre_tags",
            "count": 7,
            "skippedCount": None,
        }
        assert body["importedOn"]
        assert self._runs() == [("unresolved_genre_tags", 7, None)]

    def test_report_negative_count_then_400(self):
        response = self.pipeline.post(
            path=reverse("import-runs-unresolved-genre-tags"), data={"unresolvedGenreTagCount": -1}, format="json"
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert self._runs() == []

    def test_report_anonymous_then_401(self):
        response = APIClient().post(
            path=reverse("import-runs-unresolved-genre-tags"), data={"unresolvedGenreTagCount": 1}, format="json"
        )

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_latest_then_newest_run_per_kind(self):
        ImportRun.objects.create(kind=ImportRun.Kind.SONGS, count=1, skipped_count=0)
        ImportRun.objects.create(kind=ImportRun.Kind.SONGS, count=2, skipped_count=3)
        ImportRun.objects.create(kind=ImportRun.Kind.GENRE_GRAPH, count=10)

        response = self.api_client.get(path=reverse("import-runs-latest"))

        assert response.status_code == status.HTTP_200_OK
        body = response.json()
        assert body["regionalTree"] is None and body["unresolvedGenreTags"] is None
        assert (body["songs"]["count"], body["songs"]["skippedCount"]) == (2, 3)
        assert (body["genreGraph"]["kind"], body["genreGraph"]["count"]) == ("genre_graph", 10)

    def test_list_then_newest_first_and_filtered_by_kind(self):
        for count in (1, 2):
            ImportRun.objects.create(kind=ImportRun.Kind.SONGS, count=count, skipped_count=0)
        ImportRun.objects.create(kind=ImportRun.Kind.GENRE_GRAPH, count=3)

        all_runs = self.api_client.get(path=reverse("import-runs")).json()
        songs = self.api_client.get(path=reverse("import-runs"), data={"kind": "songs"}).json()

        assert [r["count"] for r in all_runs["results"]] == [3, 2, 1]
        assert [r["count"] for r in songs["results"]] == [2, 1]

    def test_list_unknown_kind_then_400(self):
        response = self.api_client.get(path=reverse("import-runs"), data={"kind": "nope"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_read_with_pipeline_key_then_403_and_anonymous_then_401(self):
        for name in ("import-runs", "import-runs-latest"):
            assert self.pipeline.get(path=reverse(name)).status_code == status.HTTP_403_FORBIDDEN
            assert APIClient().get(path=reverse(name)).status_code == status.HTTP_401_UNAUTHORIZED
