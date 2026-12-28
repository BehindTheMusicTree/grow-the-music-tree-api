from concurrent.futures import ThreadPoolExecutor
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.urls import reverse
from rest_framework import status
from the_music_tree_grow_contracts.curation_lists import CURATION_LISTS

from grow.curation.rows import WRITE_LOCK_ID, InvalidRow
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from tests.integration.permission.test_google_id_token_auth import VERIFY, VIEWER_CLAIMS
from tests.utils.AppTestCase import AppTestCase
from tests.utils.ModelFixtureFactory import ModelFixtureFactory

ITEM = {"item_id": "Q999999991", "reason": "testing"}
PROVENANCE = {"decision_id": "d-1", "decision_source": "gold", "reason": "testing"}
OVERVIEW_TYPE = {"item_id": "Q1", "overview_type": "current", **PROVENANCE}


class TestCase(AppTestCase):
    def _entries_url(self, list_name: str = "theme_genres") -> str:
        return reverse("curation-entries", kwargs={"list_name": list_name})

    def _entry_url(self, uuid, list_name: str = "theme_genres") -> str:
        return reverse("curation-entry", kwargs={"list_name": list_name, "uuid": uuid})

    def _create(self, row: dict, list_name: str = "theme_genres"):
        return self.api_client.post(path=self._entries_url(list_name), data={"row": row})

    def _edge(self, item_id: str, target_item_id: str, action: str = "assert", relation: str = "classification"):
        return self.api_client.post(
            path=reverse("curation-edges"),
            data={"relation": relation, "itemId": item_id, "targetItemId": target_item_id, "action": action},
            format="json",
        )

    def _history(self, uuid) -> list[HistoryEntry]:
        return list(
            HistoryEntry.objects.filter(
                content_type=ContentType.objects.get_for_model(CurationEntry), content_uuid=uuid
            ).order_by("created_on")
        )

    def test_lists_then_registry(self):
        response = self.api_client.get(path=reverse("curation-lists"))

        assert response.status_code == status.HTTP_200_OK
        lists = {lst["name"]: lst for lst in response.json()}
        assert set(lists) == set(CURATION_LISTS)
        assert lists["global_genre_pop_side"]["keyColumns"] == ["root_item_id", "pop_child_item_id"]

    def test_cultural_place_override_round_trip(self):
        name = "cultural_place_overrides"
        row = {"child_entity_id": "wall1255", "parent_entity_id": "Q231", "reason": "Walloon homeland"}
        assert self._create({**row, "parent_entity_id": "invalid"}, name).status_code == status.HTTP_400_BAD_REQUEST
        assert self._create(row, name).status_code == status.HTTP_201_CREATED
        assert self._create({**row, "parent_entity_id": "Q1537"}, name).status_code == status.HTTP_400_BAD_REQUEST
        assert (
            self._create({**row, "parent_entity_id": row["child_entity_id"]}, name).status_code
            == status.HTTP_400_BAD_REQUEST
        )
        assert self.api_client.get(path=reverse("curation-export")).json()[name] == [row]
        retired = self.api_client.get(path=self._entries_url("place_relation_overrides"))
        assert retired.status_code == status.HTTP_404_NOT_FOUND

    def test_location_alias_creation_update_and_export(self):
        name = "location_aliases"
        export_url = reverse("curation-export")
        row = {"alias_qid": "Q1", "canonical_qid": "Q2", "reason": "Same place"}
        assert self.api_client.get(path=export_url).json()[name] == []
        for column in ("alias_qid", "canonical_qid"):
            for invalid in ("LOCAL:city", "Q123@1918", "Q01", "ne:place", "abcd1234", "Q0", "Q2\n"):
                with self.subTest(column=column, invalid=invalid):
                    assert self._create({**row, column: invalid}, name).status_code == status.HTTP_400_BAD_REQUEST
        assert self._create({**row, "canonical_qid": "Q1"}, name).status_code == status.HTTP_400_BAD_REQUEST

        response = self._create(row, name)
        assert response.status_code == status.HTTP_201_CREATED
        entry_url = self._entry_url(response.json()["uuid"], name)
        assert self._create(row, name).status_code == status.HTTP_400_BAD_REQUEST
        for target in ("Q1", "Q3"):
            bad = self._create({**row, "alias_qid": "Q2", "canonical_qid": target}, name)
            assert bad.status_code == status.HTTP_400_BAD_REQUEST
            assert "Location alias targets must not themselves be aliases: " in str(bad.json())

        other = {**row, "alias_qid": "Q4"}
        assert self._create(other, name).status_code == status.HTTP_201_CREATED
        bad = self.api_client.patch(path=entry_url, data={"row": {"canonical_qid": "Q4"}}, format="json")
        assert bad.status_code == status.HTTP_400_BAD_REQUEST
        assert self.api_client.get(path=export_url).json()[name] == [row, other]

        replacement = {**row, "alias_qid": "Q3", "canonical_qid": "Q1"}
        patched = self.api_client.patch(path=entry_url, data={"row": replacement}, format="json")
        assert patched.status_code == status.HTTP_200_OK
        assert self.api_client.get(path=export_url).json()[name] == [replacement, other]

    def test_iso_3166_qids_rejects_each_rule_and_accepts_a_shared_item(self):
        name = "iso_3166_qids"
        export_url = reverse("curation-export")
        assert self.api_client.get(path=export_url).json()[name] == []
        row = {"code": "IT-TO", "decision": "map", "wikidata_id": "Q18288162", "reason": "Metropolitan city"}
        for column, invalid in (
            ("code", "it-to"),
            ("code", "ITA"),
            ("code", "IT-TOOO"),
            ("decision", "maybe"),
            ("wikidata_id", "Q0"),
            ("wikidata_id", "LOCAL:city"),
            ("wikidata_id", ""),
        ):
            with self.subTest(column=column, invalid=invalid):
                assert self._create({**row, column: invalid}, name).status_code == status.HTTP_400_BAD_REQUEST
        assert self._create({**row, "decision": "unmapped"}, name).status_code == status.HTTP_400_BAD_REQUEST
        unmapped = {"code": "AQ", "decision": "unmapped", "wikidata_id": "", "reason": "No item"}
        assert self._create({**unmapped, "wikidata_id": "Q1"}, name).status_code == status.HTTP_400_BAD_REQUEST

        assert self._create(row, name).status_code == status.HTTP_201_CREATED
        assert self._create(row, name).status_code == status.HTTP_400_BAD_REQUEST
        shared = {"code": "ES-RI", "decision": "map", "wikidata_id": "Q12345", "reason": "Shared item"}
        assert self._create(shared, name).status_code == status.HTTP_201_CREATED
        assert self._create({**shared, "code": "ES-LO"}, name).status_code == status.HTTP_201_CREATED
        assert self._create(unmapped, name).status_code == status.HTTP_201_CREATED
        exported = self.api_client.get(path=export_url).json()[name]
        assert exported == [unmapped, {**shared, "code": "ES-LO"}, shared, row]

    def test_genre_retirement_wave_approvals_accepts_only_a_sha256_fingerprint(self):
        name = "genre_retirement_wave_approvals"
        export_url = reverse("curation-export")
        assert self.api_client.get(path=export_url).json()[name] == []
        fingerprint = "a" * 64
        for invalid in ("A" * 64, "a" * 63, "g" * 64, ""):
            with self.subTest(invalid=invalid):
                body = {"fingerprint": invalid, "reason": "Reviewed wave"}
                assert self._create(body, name).status_code == status.HTTP_400_BAD_REQUEST
        assert self._create({"fingerprint": fingerprint, "reason": "Reviewed wave"}, name).status_code == (
            status.HTTP_201_CREATED
        )
        exported = self.api_client.get(path=export_url).json()[name]
        assert exported == [{"fingerprint": fingerprint, "reason": "Reviewed wave"}]

    def test_create_then_row_snake_case_and_history(self):
        response = self._create(ITEM)

        assert response.status_code == status.HTTP_201_CREATED
        body = response.json()
        assert body["row"] == ITEM
        assert "createdOn" in body
        assert body["pendingGenreCreation"] is False
        [entry] = self._history(body["uuid"])
        assert entry.action == HistoryAction.CREATED
        assert entry.actor == self.admin
        updated = self.api_client.patch(
            path=self._entry_url(body["uuid"]), data={"row": {"reason": "Reviewed again"}}, format="json"
        )
        assert updated.json()["pendingGenreCreation"] is False

    def test_list_entries_then_paginated(self):
        self._create(ITEM, "indigenous_to_exclusions")

        response = self.api_client.get(path=self._entries_url("indigenous_to_exclusions"))

        assert response.status_code == status.HTTP_200_OK
        assert ITEM in [e["row"] for e in response.json()["results"]]

    def test_lists_then_entry_counts(self):
        self._create(ITEM)

        lists = {lst["name"]: lst for lst in self.api_client.get(path=reverse("curation-lists")).json()}

        assert lists["theme_genres"]["count"] == CurationEntry.objects.filter(list_name="theme_genres").count()
        assert lists["theme_genres"]["count"] > 0

    def test_search_then_matches_key_reason_and_genre_name(self):
        self.model_fixture_factory.create_genre("Shoegaze", wikidata_id="Q999999993")
        self._create(ITEM)
        self._create({**ITEM, "item_id": "Q999999992", "reason": "noise wall"})
        self._create({**ITEM, "item_id": "Q999999993"})

        def keys(q: str) -> list[str]:
            response = self.api_client.get(path=self._entries_url(), data={"q": q})
            return sorted(e["row"]["item_id"] for e in response.json()["results"])

        assert keys("Q999999991") == ["Q999999991"]
        assert keys("wall") == ["Q999999992"]
        assert keys("shoegaze") == ["Q999999993"]

    def test_ordering_then_most_recent_first(self):
        self._create({**ITEM, "item_id": "Q999999992"})
        self._create(ITEM)

        response = self.api_client.get(path=self._entries_url(), data={"ordering": "-updated_on"})

        assert [e["row"]["item_id"] for e in response.json()["results"][:2]] == ["Q999999991", "Q999999992"]

    def test_unknown_ordering_then_400(self):
        response = self.api_client.get(path=self._entries_url(), data={"ordering": "reason"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_entries_then_labels_for_every_item_id_column(self):
        self.model_fixture_factory.create_genre("Rock", wikidata_id="Q999999991")
        self.model_fixture_factory.create_genre("Blues", wikidata_id="Q999999992")
        self._create(
            {"root_item_id": "Q999999991", "pop_child_item_id": "Q999999992", "reason": "r"}, "global_genre_pop_side"
        )

        response = self.api_client.get(path=self._entries_url("global_genre_pop_side"), data={"q": "Q99999999"})

        labels = response.json()["labels"]

        assert labels == {"Q999999991": "Rock", "Q999999992": "Blues"}

    def test_rules_then_entries_referencing_item_by_key_value_and_composite_key(self):
        self.model_fixture_factory.create_genre("Rock", wikidata_id="Q999999991")
        self._create(ITEM)
        # Stored directly: the validated paths refuse an edge into an excluded genre.
        GenreEdgeRule.objects.bulk_create(
            [
                GenreEdgeRule(relation=relation, item_id=item, target_item_id="Q999999991", action="assert", reason="r")
                for relation, item in (("classification", "Q999999992"), ("influence", "Q999999993"))
            ]
        )
        self._create({**ITEM, "item_id": "Q9999999910"})

        response = self.api_client.get(path=reverse("curation-rules"), data={"item_id": "Q999999991"})

        assert response.status_code == status.HTTP_200_OK
        assert [(r["listName"], r["row"]["item_id"]) for r in response.json()["results"]] == [
            ("theme_genres", "Q999999991"),
        ]
        assert [(r["row"]["relation"], r["row"]["item_id"]) for r in response.json()["edges"]] == [
            ("classification", "Q999999992"),
            ("influence", "Q999999993"),
        ]
        assert response.json()["labels"] == {"Q999999991": "Rock"}

    def test_rules_with_invalid_item_id_then_400(self):
        response = self.api_client.get(path=reverse("curation-rules"), data={"item_id": "rock"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_get_entry_then_200_and_row(self):
        uuid = self._create(ITEM).json()["uuid"]

        response = self.api_client.get(self._entry_url(uuid))

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["uuid"] == uuid
        assert response.json()["row"] == ITEM

    def test_get_entry_unknown_uuid_then_404(self):
        response = self.api_client.get(self._entry_url("00000000-0000-0000-0000-000000000000"))

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_get_entry_unknown_list_then_404(self):
        uuid = self._create(ITEM).json()["uuid"]

        response = self.api_client.get(self._entry_url(uuid, "no_such_list"))

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_get_entry_wrong_list_then_404(self):
        uuid = self._create(ITEM).json()["uuid"]

        response = self.api_client.get(self._entry_url(uuid, "umbrella_non_stylistic_genres"))

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_patch_then_merged_and_history(self):
        uuid = self._create(ITEM).json()["uuid"]

        response = self.api_client.patch(self._entry_url(uuid), {"row": {"reason": "changed"}}, format="json")

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["row"] == {**ITEM, "reason": "changed"}
        assert [h.action for h in self._history(uuid)] == [HistoryAction.CREATED, HistoryAction.UPDATED]

    def test_delete_then_gone_and_history(self):
        uuid = self._create(ITEM).json()["uuid"]

        response = self.api_client.delete(self._entry_url(uuid))

        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert not CurationEntry.objects.filter(uuid=uuid).exists()
        assert self._history(uuid)[-1].action == HistoryAction.DELETED

    def test_composite_key_then_split_back(self):
        row = {"root_item_id": "Q11399", "pop_child_item_id": "LOCAL:test-pop-child", "reason": "r"}

        response = self._create(row, "global_genre_pop_side")

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["row"] == row
        assert CurationEntry.objects.get(uuid=response.json()["uuid"]).key == "Q11399\tLOCAL:test-pop-child"

    def test_second_pop_child_for_root_then_400(self):
        self._create({"root_item_id": "Q11399", "pop_child_item_id": "Q484641", "reason": "r"}, "global_genre_pop_side")

        response = self._create(
            {"root_item_id": "Q11399", "pop_child_item_id": "Q1072283", "reason": "r"}, "global_genre_pop_side"
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Q484641" in str(response.json())

    def test_patch_pop_child_of_same_root_then_200(self):
        row = {"root_item_id": "Q11399", "pop_child_item_id": "Q484641", "reason": "r"}
        uuid = self._create(row, "global_genre_pop_side").json()["uuid"]

        response = self.api_client.patch(
            self._entry_url(uuid, "global_genre_pop_side"),
            {"row": {**row, "pop_child_item_id": "Q1072283"}},
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK

    def test_upsert_second_pop_child_for_root_then_invalid(self):
        CurationEntry.objects.upsert(
            "global_genre_pop_side", {"root_item_id": "Q11399", "pop_child_item_id": "Q484641", "reason": "r"}
        )

        with self.assertRaises(InvalidRow):
            CurationEntry.objects.upsert(
                "global_genre_pop_side",
                {"root_item_id": "Q11399", "pop_child_item_id": "Q1072283", "reason": "r"},
            )

    def test_bool_column_then_coerced(self):
        row = {"musicbrainz_genre_name": "rap", "item_id": "Q45981", "is_default": "true", "reason": "r"}

        response = self._create(row, "genre_disambiguation")

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["row"]["is_default"] is True

    def test_musicbrainz_free_genre_tag_then_listed_and_keyed_by_tag_name(self):
        row = {"musicbrainz_tag_name": "vgm", "reason": "video game music is a genre"}

        response = self._create(row, "musicbrainz_free_genre_tags")

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["row"] == row
        assert self._create(row, "musicbrainz_free_genre_tags").status_code == status.HTTP_400_BAD_REQUEST
        lists = {lst["name"]: lst for lst in self.api_client.get(path=reverse("curation-lists")).json()}
        assert lists["musicbrainz_free_genre_tags"]["keyColumns"] == ["musicbrainz_tag_name"]

    def test_genre_disambiguation_then_candidates_per_tag(self):
        default = self._create(
            {"musicbrainz_genre_name": "rap", "item_id": "Q45981", "is_default": "true", "reason": "testing"},
            "genre_disambiguation",
        )
        other = self._create(
            {"musicbrainz_genre_name": "rap", "item_id": "Q850412", "is_default": False, "reason": "testing"},
            "genre_disambiguation",
        )
        hint = self._create(
            {"musicbrainz_genre_name": "rap", "item_id": "Q850412", "context_item_id": "Q11401", "reason": "testing"},
            "genre_disambiguation_context",
        )
        bad_hint = self._create(
            {"musicbrainz_genre_name": "rap", "item_id": "Q850412", "context_item_id": "hip hop", "reason": "testing"},
            "genre_disambiguation_context",
        )

        assert default.status_code == status.HTTP_201_CREATED
        assert default.json()["row"]["is_default"] is True
        assert other.status_code == status.HTTP_201_CREATED
        assert hint.status_code == status.HTTP_201_CREATED
        assert bad_hint.status_code == status.HTTP_400_BAD_REQUEST

    def test_invalid_row_then_400(self):
        for row in (
            {**ITEM, "item_id": "not-a-qid"},
            {**ITEM, "extra": "x"},
            {"item_id": "Q999999991"},
        ):
            assert self._create(row).status_code == status.HTTP_400_BAD_REQUEST, row

    def test_duplicate_key_then_400(self):
        self._create(ITEM)

        assert self._create(ITEM).status_code == status.HTTP_400_BAD_REQUEST

    def test_exclusive_lists_then_400(self):
        self._create(ITEM, "theme_genres")

        response = self._create(ITEM, "technique_genres")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "theme_genres" in str(response.json())

    def test_non_exclusive_lists_then_both_allowed(self):
        self._create(ITEM, "theme_genres")

        assert self._create(ITEM, "indigenous_to_exclusions").status_code == 201

    def test_entity_lists_then_accept_glottocodes_and_qids(self):
        exclusion = self._create({"entity_id": "bret1244", "reason": "testing"}, "entity_exclusions")
        lineage = self._create(
            {"member_entity_id": "Q1", "head_entity_id": "bret1244", "action": "add", "reason": "testing"},
            "entity_lineage_overrides",
        )

        assert exclusion.status_code == status.HTTP_201_CREATED
        assert lineage.status_code == status.HTTP_201_CREATED

    def test_entity_id_then_rejects_other_shapes(self):
        response = self._create({"entity_id": "Genre", "reason": "testing"}, "entity_exclusions")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "entityId" in str(response.json()) or "entity_id" in str(response.json())

    def test_entity_additions_then_accept_qids_only(self):
        ok = self._create({"entity_id": "Q141814080", "reason": "testing"}, "entity_additions")
        glottocode = self._create({"entity_id": "bret1244", "reason": "testing"}, "entity_additions")

        assert ok.status_code == status.HTTP_201_CREATED
        assert glottocode.status_code == status.HTTP_400_BAD_REQUEST

    def test_entity_additions_then_entity_kind_optional_and_enumerated(self):
        blank = self._create({"entity_id": "Q141814080", "reason": "testing"}, "entity_additions")
        zone = self._create(
            {"entity_id": "Q7057805", "entity_kind": "cultural_region", "reason": "testing"}, "entity_additions"
        )
        city = self._create({"entity_id": "Q12345", "entity_kind": "city", "reason": "testing"}, "entity_additions")
        admin = self._create(
            {"entity_id": "Q1173", "entity_kind": "subdivision", "reason": "testing"}, "entity_additions"
        )
        former_state = self._create(
            {"entity_id": "Q11768", "entity_kind": "historical_country", "reason": "testing"}, "entity_additions"
        )
        old_name = self._create(
            {"entity_id": "Q1174", "entity_kind": "admin_unit", "reason": "testing"}, "entity_additions"
        )
        country = self._create(
            {"entity_id": "Q207353", "entity_kind": "country", "reason": "testing"}, "entity_additions"
        )
        bad = self._create(
            {"entity_id": "Q128011", "entity_kind": "continent", "reason": "testing"}, "entity_additions"
        )

        assert former_state.status_code == status.HTTP_400_BAD_REQUEST
        assert old_name.status_code == status.HTTP_400_BAD_REQUEST
        assert country.status_code == status.HTTP_201_CREATED
        assert country.json()["row"]["entity_kind"] == "country"
        assert admin.status_code == status.HTTP_201_CREATED
        assert admin.json()["row"]["entity_kind"] == "subdivision"
        assert city.status_code == status.HTTP_201_CREATED
        assert city.json()["row"]["entity_kind"] == "city"
        assert blank.status_code == status.HTTP_201_CREATED
        assert blank.json()["row"]["entity_kind"] == ""
        assert zone.status_code == status.HTTP_201_CREATED
        assert zone.json()["row"]["entity_kind"] == "cultural_region"
        assert bad.status_code == status.HTTP_400_BAD_REQUEST

    def test_export_then_entity_addition_stored_without_entity_kind_has_blank_kind(self):
        CurationEntry.objects.create(list_name="entity_additions", key="Q141814080", values={}, reason="legacy")

        export = self.api_client.get(path=reverse("curation-export")).json()

        assert export["entity_additions"] == [{"entity_id": "Q141814080", "entity_kind": "", "reason": "legacy"}]

    def test_export_then_song_genre_rows_carry_provenance_columns(self):
        CurationEntry.objects.create(
            list_name="song_genre",
            key="mbid-1",
            values={"genre_item_id": "Q11399", "decision_id": "admin-1", "decision_source": "admin curation"},
            reason="grow admin edit",
        )

        export = self.api_client.get(path=reverse("curation-export")).json()

        assert export["song_genre"] == [
            {
                "musicbrainz_recording_id": "mbid-1",
                "genre_item_id": "Q11399",
                "decision_id": "admin-1",
                "decision_source": "admin curation",
                "reason": "grow admin edit",
            }
        ]

    def test_time_span_override_then_years_optional_integers(self):
        ok = self._create(
            {
                "entity_id": "Q153836",
                "start_year": "-3500",
                "end_year": "",
                "is_open_ended": "",
                "is_open_start": "",
                "reason": "testing",
            },
            "entity_time_span_overrides",
        )
        bad = self._create(
            {
                "entity_id": "Q153837",
                "start_year": "early",
                "end_year": "",
                "is_open_ended": "",
                "is_open_start": "",
                "reason": "testing",
            },
            "entity_time_span_overrides",
        )

        assert ok.status_code == status.HTTP_201_CREATED
        assert ok.json()["row"]["start_year"] == "-3500"
        assert bad.status_code == status.HTTP_400_BAD_REQUEST

    def test_time_span_override_then_open_ended_excludes_end_year(self):
        ok = self._create(
            {
                "entity_id": "Q13703",
                "start_year": "",
                "end_year": "",
                "is_open_ended": True,
                "is_open_start": "",
                "reason": "testing",
            },
            "entity_time_span_overrides",
        )
        bad = self._create(
            {
                "entity_id": "Q13704",
                "start_year": "",
                "end_year": "1521",
                "is_open_ended": True,
                "is_open_start": "",
                "reason": "testing",
            },
            "entity_time_span_overrides",
        )
        plain = self._create(
            {
                "entity_id": "Q13705",
                "start_year": "",
                "end_year": "1521",
                "is_open_ended": "",
                "is_open_start": "",
                "reason": "testing",
            },
            "entity_time_span_overrides",
        )
        legacy_key = "Q13706"
        CurationEntry.objects.create(
            list_name="entity_time_span_overrides",
            key=legacy_key,
            values={"start_year": "100", "end_year": ""},
            reason="legacy",
        )
        export = self.api_client.get(path=reverse("curation-export")).json()
        rows = {r["entity_id"]: r for r in export["entity_time_span_overrides"]}

        assert ok.status_code == status.HTTP_201_CREATED
        assert ok.json()["row"]["is_open_ended"] is True
        assert bad.status_code == status.HTTP_400_BAD_REQUEST
        assert "end_year" in str(bad.json())
        assert plain.status_code == status.HTTP_201_CREATED
        assert rows["Q13703"]["is_open_ended"] == "true"
        assert rows["Q13705"]["is_open_ended"] == ""
        assert rows[legacy_key]["is_open_ended"] == ""

    def test_time_span_override_then_open_start_excludes_start_year(self):
        ok = self._create(
            {
                "entity_id": "Q13707",
                "start_year": "",
                "end_year": "",
                "is_open_ended": True,
                "is_open_start": True,
                "reason": "testing",
            },
            "entity_time_span_overrides",
        )
        bad = self._create(
            {
                "entity_id": "Q13708",
                "start_year": "1620",
                "end_year": "",
                "is_open_ended": "",
                "is_open_start": True,
                "reason": "testing",
            },
            "entity_time_span_overrides",
        )
        legacy_key = "Q13709"
        CurationEntry.objects.create(
            list_name="entity_time_span_overrides",
            key=legacy_key,
            values={"start_year": "100", "end_year": ""},
            reason="legacy",
        )
        export = self.api_client.get(path=reverse("curation-export")).json()
        rows = {r["entity_id"]: r for r in export["entity_time_span_overrides"]}

        assert ok.status_code == status.HTTP_201_CREATED
        assert ok.json()["row"]["is_open_start"] is True
        assert bad.status_code == status.HTTP_400_BAD_REQUEST
        assert "start_year" in str(bad.json())
        assert rows["Q13707"]["is_open_start"] == "true"
        assert rows[legacy_key]["is_open_start"] == ""

    def test_region_override_then_region_id_enumerated(self):
        ok = self._create({"entity_id": "Q12560", "region_id": "asia", "reason": "testing"}, "region_overrides")
        religion = self._create(
            {"entity_id": "Q9592", "region_id": "religions", "reason": "testing"}, "region_overrides"
        )
        bad = self._create({"entity_id": "Q12561", "region_id": "antarctica", "reason": "testing"}, "region_overrides")

        assert ok.status_code == status.HTTP_201_CREATED
        assert religion.status_code == status.HTTP_201_CREATED
        assert bad.status_code == status.HTTP_400_BAD_REQUEST

    def test_export_then_empty_region_overrides_list_present(self):
        export = self.api_client.get(path=reverse("curation-export")).json()

        assert export["region_overrides"] == []
        assert list(CURATION_LISTS["region_overrides"].columns) == ["entity_id", "region_id", "reason"]

    def test_lineage_override_then_action_enumerated(self):
        row = {"member_entity_id": "Q713750", "head_entity_id": "Q183", "reason": "testing"}
        ok = self._create({**row, "action": "add"}, "entity_lineage_overrides")
        bad = self._create({**row, "member_entity_id": "Q713751", "action": "replace"}, "entity_lineage_overrides")

        assert ok.status_code == status.HTTP_201_CREATED
        assert bad.status_code == status.HTTP_400_BAD_REQUEST

    def test_lineage_override_then_entity_ids_validated(self):
        bad = self._create(
            {"member_entity_id": "Q713750", "head_entity_id": "Germany", "action": "add", "reason": "testing"},
            "entity_lineage_overrides",
        )

        assert bad.status_code == status.HTTP_400_BAD_REQUEST
        assert "Glottocode" in str(bad.json())

    def test_export_then_empty_entity_lineage_overrides_list_present(self):
        export = self.api_client.get(path=reverse("curation-export")).json()

        assert export["entity_lineage_overrides"] == []
        assert list(CURATION_LISTS["entity_lineage_overrides"].columns) == [
            "member_entity_id",
            "head_entity_id",
            "action",
            "reason",
        ]

    def test_succession_removal_then_distinct_entity_ids_required(self):
        row = {"predecessor_entity_id": "Q713750", "successor_entity_id": "Q183", "reason": "testing"}
        ok = self._create(row, "entity_succession_removals")
        same = self._create({**row, "successor_entity_id": "Q713750"}, "entity_succession_removals")
        bad = self._create({**row, "successor_entity_id": "Germany"}, "entity_succession_removals")

        assert ok.status_code == status.HTTP_201_CREATED
        assert same.status_code == status.HTTP_400_BAD_REQUEST
        assert bad.status_code == status.HTTP_400_BAD_REQUEST

    def test_historical_period_then_region_must_differ_from_period(self):
        row = {"period_entity_id": "Q713750", "region_entity_id": "Q183", "reason": "testing"}
        ok = self._create(row, "historical_periods")
        same = self._create(
            {"period_entity_id": "Q1", "region_entity_id": "Q1", "reason": "testing"}, "historical_periods"
        )

        bad_region = self._create(
            {**row, "period_entity_id": "Q2", "region_entity_id": "Germany"}, "historical_periods"
        )

        assert ok.status_code == status.HTTP_201_CREATED
        assert same.status_code == status.HTTP_400_BAD_REQUEST
        assert "period_entity_id" in str(same.json())
        assert bad_region.status_code == status.HTTP_400_BAD_REQUEST

    def test_entity_period_splits_then_end_must_follow_start(self):
        row = {"wikidata_id": "Q33946", "start_year": "1918", "reason": "testing"}
        ok = self._create({**row, "end_year": "1939", "entity_kind": "country"}, "entity_period_splits")
        open_end = self._create({**row, "start_year": "1945", "end_year": ""}, "entity_period_splits")
        backwards = self._create({**row, "start_year": "1945", "end_year": "1945"}, "entity_period_splits")

        assert ok.status_code == status.HTTP_201_CREATED
        assert open_end.status_code == status.HTTP_201_CREATED
        assert backwards.status_code == status.HTTP_400_BAD_REQUEST
        assert "end_year" in str(backwards.json())

    def test_export_then_empty_succession_removals_and_historical_periods_present(self):
        export = self.api_client.get(path=reverse("curation-export")).json()

        assert export["entity_succession_removals"] == []
        assert export["historical_periods"] == []
        assert export["entity_period_splits"] == []

    def test_tradition_lists_then_accept_qids_only(self):
        addition = self._create({"wikidata_id": "Q1234", "reason": "testing"}, "tradition_additions")
        exclusion = self._create({"wikidata_id": "Q1235", "reason": "testing"}, "tradition_exclusions")
        bad = self._create({"wikidata_id": "bret1244", "reason": "testing"}, "tradition_additions")

        assert addition.status_code == status.HTTP_201_CREATED
        assert exclusion.status_code == status.HTTP_201_CREATED
        assert bad.status_code == status.HTTP_400_BAD_REQUEST

    def test_tradition_placement_override_then_empty_fields_keep_derived(self):
        ok = self._create(
            {"wikidata_id": "Q1236", "entity_id": "", "start_year": "1200", "end_year": "", "reason": "testing"},
            "tradition_placement_overrides",
        )
        entity = self._create(
            {"wikidata_id": "Q1237", "entity_id": "bret1244", "start_year": "", "end_year": "", "reason": "testing"},
            "tradition_placement_overrides",
        )
        no_key = self._create(
            {"wikidata_id": "", "entity_id": "", "start_year": "1200", "end_year": "", "reason": "testing"},
            "tradition_placement_overrides",
        )

        assert ok.status_code == status.HTTP_201_CREATED
        assert entity.status_code == status.HTTP_201_CREATED
        assert no_key.status_code == status.HTTP_400_BAD_REQUEST

    def test_tradition_placement_override_then_one_row_per_tradition(self):
        row = {"wikidata_id": "Q1236", "entity_id": "Q148", "start_year": "", "end_year": "", "reason": "testing"}

        first = self._create(row, "tradition_placement_overrides")
        second = self._create({**row, "entity_id": "Q865"}, "tradition_placement_overrides")

        assert first.status_code == status.HTTP_201_CREATED
        assert second.status_code == status.HTTP_400_BAD_REQUEST

    def test_tradition_extra_places_then_keyed_by_tradition_and_entity(self):
        row = {"wikidata_id": "Q5619688", "entity_id": "Q148", "reason": "testing"}

        first = self._create(row, "tradition_extra_places")
        other_place = self._create({**row, "entity_id": "Q865"}, "tradition_extra_places")
        duplicate = self._create(row, "tradition_extra_places")
        bad_tradition = self._create({**row, "wikidata_id": "bret1244"}, "tradition_extra_places")

        assert first.status_code == status.HTTP_201_CREATED
        assert other_place.status_code == status.HTTP_201_CREATED
        assert duplicate.status_code == status.HTTP_400_BAD_REQUEST
        assert bad_tradition.status_code == status.HTTP_400_BAD_REQUEST

    def test_export_then_tradition_extra_places_rows(self):
        self._create({"wikidata_id": "Q5619688", "entity_id": "Q148", "reason": "testing"}, "tradition_extra_places")

        export = self.api_client.get(path=reverse("curation-export")).json()

        assert export["tradition_extra_places"] == [
            {"wikidata_id": "Q5619688", "entity_id": "Q148", "reason": "testing"}
        ]

    def test_genre_origins_then_keyed_by_genre_and_place(self):
        row = {"item_id": "Q11399", "place_id": "Q30", "reason": "testing"}

        first = self._create(row, "genre_origins")
        other_place = self._create({**row, "place_id": "Q145"}, "genre_origins")
        duplicate = self._create(row, "genre_origins")

        assert first.status_code == status.HTTP_201_CREATED
        assert other_place.status_code == status.HTTP_201_CREATED
        assert duplicate.status_code == status.HTTP_400_BAD_REQUEST

    def test_export_then_genre_origins_rows(self):
        self._create({"item_id": "Q11399", "place_id": "Q30", "reason": "testing"}, "genre_origins")

        export = self.api_client.get(path=reverse("curation-export")).json()

        assert export["genre_origins"] == [{"item_id": "Q11399", "place_id": "Q30", "reason": "testing"}]

    def test_overview_type_then_type_and_provenance_enforced(self):
        name = "regional_overview_types"
        row = {**OVERVIEW_TYPE, "overview_type": "historical"}

        first = self._create(row, name)
        CurationEntry.objects.create(
            list_name="genre_additions",
            key="LOCAL:region-europe",
            values={
                "item_id": "LOCAL:region-europe",
                "is_overview": True,
                "label": "Europe",
                **PROVENANCE,
                "decision_id": "d-0",
            },
            reason="testing",
        )
        local = self._create({**row, "item_id": "LOCAL:region-europe", "decision_id": "d-2"}, name)
        duplicate = self._create(row, name)
        bad_type = self._create({**row, "item_id": "Q2", "decision_id": "d-3", "overview_type": "former"}, name)
        no_reason = self._create({**row, "item_id": "Q3", "decision_id": "d-4", "reason": " "}, name)
        no_decision = self._create({**row, "item_id": "Q4", "decision_id": ""}, name)
        bad_id = self._create({**row, "item_id": "LOCAL:Bad Slug", "decision_id": "d-5"}, name)

        assert first.status_code == status.HTTP_201_CREATED
        assert local.status_code == status.HTTP_201_CREATED
        for rejected in (duplicate, bad_type, no_reason, no_decision, bad_id):
            assert rejected.status_code == status.HTTP_400_BAD_REQUEST

    def test_export_then_overview_type_rows(self):
        self._create(OVERVIEW_TYPE, "regional_overview_types")

        export = self.api_client.get(path=reverse("curation-export")).json()

        assert export["regional_overview_types"] == [OVERVIEW_TYPE]
        assert "overview_status_overrides" not in export

    def test_b13_regional_anchoring_creation_is_frozen_then_rejected(self):
        anchoring = {"item_id": "Q1", "overview_item_id": "LOCAL:ghost", **PROVENANCE}

        response = self._create(anchoring, "regional_anchorings")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Frozen: use place_anchorings" in str(response.json())

    def test_r21_contradicting_pair_then_rejected(self):
        added = self._edge("Q1", "Q2")
        prohibited = self._edge("Q1", "Q2", action="prohibit")

        assert added.status_code == status.HTTP_201_CREATED
        assert prohibited.status_code == status.HTTP_400_BAD_REQUEST

    def test_local_genre_membership_exported_without_expression_styles(self):
        declare = {"item_id": "LOCAL:french-dub", "is_overview": False, "label": "French dub", **PROVENANCE}

        rejected = self._create({**declare, "is_overview": "expression"}, "genre_additions")
        assert rejected.status_code == status.HTTP_400_BAD_REQUEST
        assert self._create(declare, "genre_additions").status_code == status.HTTP_201_CREATED
        assert self._edge("LOCAL:french-dub", "Q2").status_code == status.HTTP_201_CREATED
        retired_list = self.api_client.get(path=reverse("curation-entries", kwargs={"list_name": "expression_styles"}))
        assert retired_list.status_code == status.HTTP_404_NOT_FOUND
        export = self.api_client.get(path=reverse("curation-export"))
        assert export.status_code == status.HTTP_200_OK
        payload = export.json()
        assert "expression_styles" not in payload
        assert [r["target_item_id"] for r in payload["edges"] if r["item_id"] == "LOCAL:french-dub"] == ["Q2"]

    def _declared_and_referenced_local(self):
        declare = CurationEntry.objects.create(
            list_name="genre_additions",
            key="LOCAL:x",
            values={"item_id": "LOCAL:x", "is_overview": False, "label": "X", **PROVENANCE},
            reason="testing",
        )
        assert self._edge("Q1", "LOCAL:x").status_code == status.HTTP_201_CREATED
        return declare.uuid

    def test_delete_referenced_local_identity_then_rejected_and_kept(self):
        uuid = self._declared_and_referenced_local()

        response = self.api_client.delete(path=self._entry_url(uuid, "genre_additions"))

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert CurationEntry.objects.filter(uuid=uuid).exists()

    def test_rename_referenced_local_identity_then_rejected(self):
        uuid = self._declared_and_referenced_local()

        response = self.api_client.patch(
            path=self._entry_url(uuid, "genre_additions"), data={"row": {"item_id": "LOCAL:y"}}, format="json"
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert CurationEntry.objects.get(uuid=uuid).key == "LOCAL:x"

    def _addition(self) -> CurationEntry:
        return CurationEntry.objects.create(
            list_name="genre_additions",
            key="LOCAL:x",
            values={
                "item_id": "LOCAL:x",
                "is_overview": False,
                "label": "X",
                "decision_id": "d-add",
                "decision_source": "gold",
                "reason": "r",
            },
            reason="r",
        )

    def _merge_from_local(self) -> None:
        CurationEntry.objects.create(
            list_name="genre_merges",
            key="LOCAL:x\tQ1",
            values={"operation": "merge", "decision_id": "d-1", "decision_source": "gold"},
            reason="r",
        )

    def _held_local(self) -> CurationEntry:
        ModelFixtureFactory(None).create_genre("X", wikidata_id="LOCAL:x")
        return self._addition()

    def test_delete_addition_of_held_local_genre_then_rejected_and_kept(self):
        addition = self._held_local()

        response = self.api_client.delete(path=self._entry_url(addition.uuid, "genre_additions"))

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "LOCAL:x" in str(response.json())
        assert CurationEntry.objects.filter(uuid=addition.uuid).exists()

    def test_rename_addition_of_held_local_genre_then_rejected(self):
        addition = self._held_local()

        response = self.api_client.patch(
            path=self._entry_url(addition.uuid, "genre_additions"),
            data={"row": {"item_id": "LOCAL:y"}},
            format="json",
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert CurationEntry.objects.get(uuid=addition.uuid).key == "LOCAL:x"

    def test_flip_addition_of_held_local_genre_to_overview_then_rejected(self):
        addition = self._held_local()

        response = self.api_client.patch(
            path=self._entry_url(addition.uuid, "genre_additions"),
            data={"row": {"is_overview": True}},
            format="json",
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not CurationEntry.objects.get(uuid=addition.uuid).values.get("is_overview")

    def test_delete_root_placing_held_local_genre_then_rejected(self):
        self._held_local()
        root = CurationEntry.objects.create(
            list_name="global_roots",
            key="LOCAL:x",
            values={"decision_id": "d-1", "decision_source": "gold"},
            reason="r",
        )

        response = self.api_client.delete(path=self._entry_url(root.uuid, "global_roots"))

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert CurationEntry.objects.filter(uuid=root.uuid).exists()

    def test_delete_addition_of_removed_local_genre_then_accepted(self):
        addition = self._addition()

        response = self.api_client.delete(path=self._entry_url(addition.uuid, "genre_additions"))

        assert response.status_code == status.HTTP_204_NO_CONTENT

    def test_delete_edge_placing_held_local_genre_then_rejected(self):
        self._held_local()
        rule = GenreEdgeRule.objects.create(
            relation="classification", item_id="LOCAL:x", target_item_id="Q1", action="assert"
        )

        response = self.api_client.delete(path=reverse("curation-edge", kwargs={"uuid": rule.uuid}))

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert GenreEdgeRule.objects.filter(pk=rule.pk).exists()

    def test_unparent_edge_of_held_local_genre_then_rejected(self):
        self._held_local()
        rule = GenreEdgeRule.objects.create(
            relation="classification", item_id="LOCAL:x", target_item_id="Q1", action="assert"
        )

        response = self.api_client.patch(
            path=reverse("curation-edge", kwargs={"uuid": rule.uuid}), data={"targetItemId": None}, format="json"
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        rule.refresh_from_db()
        assert rule.target_item_id == "Q1"

    def test_delete_addition_named_by_merge_then_rejected_and_kept(self):
        addition = self._addition()
        self._merge_from_local()

        response = self.api_client.delete(path=self._entry_url(addition.uuid, "genre_additions"))

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "genre merge" in str(response.json())
        assert CurationEntry.objects.filter(uuid=addition.uuid).exists()

    def test_rename_addition_named_by_merge_then_rejected(self):
        addition = self._addition()
        self._merge_from_local()

        response = self.api_client.patch(
            path=self._entry_url(addition.uuid, "genre_additions"),
            data={"row": {"item_id": "LOCAL:y"}},
            format="json",
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert CurationEntry.objects.get(uuid=addition.uuid).key == "LOCAL:x"

    def test_relabel_addition_named_by_merge_then_accepted(self):
        addition = self._addition()
        self._merge_from_local()

        response = self.api_client.patch(
            path=self._entry_url(addition.uuid, "genre_additions"),
            data={"row": {"label": "Y"}},
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK

    def test_delete_addition_named_by_edge_then_rejected(self):
        addition = self._addition()
        GenreEdgeRule.objects.create(relation="classification", item_id="Q1", target_item_id="LOCAL:x", action="assert")

        response = self.api_client.delete(path=self._entry_url(addition.uuid, "genre_additions"))

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert CurationEntry.objects.filter(uuid=addition.uuid).exists()

    def test_delete_or_relabel_unreferenced_addition_then_accepted(self):
        addition = self._addition()
        relabel = self.api_client.patch(
            path=self._entry_url(addition.uuid, "genre_additions"),
            data={"row": {"label": "Y"}},
            format="json",
        )
        assert relabel.status_code == status.HTTP_200_OK

        self._merge_from_local()
        CurationEntry.objects.filter(list_name="genre_merges").delete()
        response = self.api_client.delete(path=self._entry_url(addition.uuid, "genre_additions"))

        assert response.status_code == status.HTTP_204_NO_CONTENT

    def test_graph_lists_round_trip_and_validation(self):
        rows = {
            "genre_additions": {"item_id": "LOCAL:x", "is_overview": False, "label": "X", **PROVENANCE},
            "global_roots": {"item_id": "Q1", **PROVENANCE},
        }
        for index, (name, row) in enumerate(rows.items()):
            assert self._create({**row, "decision_id": f"ok-{index}"}, name).status_code == status.HTTP_201_CREATED
            assert self._create({**row, "reason": ""}, name).status_code == status.HTTP_400_BAD_REQUEST
            assert self._create({**row, "decision_source": ""}, name).status_code == status.HTTP_400_BAD_REQUEST
        assert (
            self._create(
                {**rows["genre_additions"], "item_id": "Q5", "is_overview": False, "decision_id": "z"},
                "genre_additions",
            ).status_code
            == status.HTTP_400_BAD_REQUEST
        )

    def test_classification_edges_contradiction_cycle_and_undeclared_local_rejected(self):
        assert self._edge("Q1", "Q2").status_code == status.HTTP_201_CREATED

        prohibit = self._edge("Q1", "Q2", action="prohibit")
        cycle = self._edge("Q2", "Q1")
        undeclared = self._edge("Q3", "LOCAL:nowhere")

        for rejected in (prohibit, cycle, undeclared):
            assert rejected.status_code in (status.HTTP_400_BAD_REQUEST, status.HTTP_409_CONFLICT), rejected.content
        assert GenreEdgeRule.objects.filter(item_id__in=["Q1", "Q2", "Q3"]).count() == 1

    def test_tradition_link_override_then_kind_and_action_enumerated(self):
        row = {
            "from_wikidata_id": "Q1",
            "to_wikidata_id": "Q2",
            "kind": "lineage",
            "action": "add",
            "reason": "testing",
        }

        ok = self._create(row, "tradition_link_overrides")
        other_kind = self._create({**row, "kind": "association"}, "tradition_link_overrides")
        bad_kind = self._create({**row, "kind": "influence"}, "tradition_link_overrides")
        bad_action = self._create({**row, "to_wikidata_id": "Q3", "action": "move"}, "tradition_link_overrides")

        assert ok.status_code == status.HTTP_201_CREATED
        assert other_kind.status_code == status.HTTP_201_CREATED
        assert bad_kind.status_code == status.HTTP_400_BAD_REQUEST
        assert bad_action.status_code == status.HTTP_400_BAD_REQUEST

    def test_unknown_list_then_404(self):
        assert self.api_client.get(path=self._entries_url("nope")).status_code == status.HTTP_404_NOT_FOUND

    def test_anonymous_then_401(self):
        self.api_client.credentials()

        assert self.api_client.get(path=reverse("curation-lists")).status_code == status.HTTP_401_UNAUTHORIZED
        assert self.api_client.get(path=reverse("curation-export")).status_code == status.HTTP_401_UNAUTHORIZED

    def test_pipeline_key_then_export_only(self):
        self.api_client.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)

        assert self.api_client.get(path=reverse("curation-export")).status_code == status.HTTP_200_OK
        assert self.api_client.get(path=self._entries_url()).status_code == status.HTTP_403_FORBIDDEN
        assert self._create(ITEM).status_code == status.HTTP_403_FORBIDDEN

    def test_curator_key_then_entries_only_attributed_to_curation_bot(self):
        self.api_client.credentials(HTTP_X_API_KEY=settings.CURATION_API_KEY)

        created = self._create(ITEM)
        uuid = created.json()["uuid"]
        patched = self.api_client.patch(path=self._entry_url(uuid), data={"row": {"reason": "edited"}}, format="json")
        listed = self.api_client.get(path=self._entries_url())
        deleted = self.api_client.delete(path=self._entry_url(uuid))

        assert created.status_code == status.HTTP_201_CREATED
        assert patched.status_code == status.HTTP_200_OK
        assert listed.status_code == status.HTTP_200_OK
        assert deleted.status_code == status.HTTP_204_NO_CONTENT
        assert {h.actor.username for h in self._history(uuid)} == {"curation-bot"}
        assert self.api_client.get(path=reverse("curation-export")).status_code == status.HTTP_403_FORBIDDEN
        assert self.api_client.get(path=reverse("curation-lists")).status_code == status.HTTP_403_FORBIDDEN

    def test_export_then_csv_rows_snake_case(self):
        GenreEdgeRule.objects.upsert("classification", ITEM["item_id"], "Q11399", action="assert", reason="r")

        export = self.api_client.get(path=reverse("curation-export")).json()

        assert set(export) == {*CURATION_LISTS, "edges", "exported_on"}
        assert not {
            "canonical_parent",
            "accepted_global_roots",
            "regional_genre_parent",
            "regional_overviews",
            "secondary_parents",
            "regional_memberships",
            "genre_derivations",
        } & set(export)
        edge = next(e for e in export["edges"] if e["item_id"] == ITEM["item_id"])
        assert edge == {
            "decision_id": edge["decision_id"],
            "item_id": ITEM["item_id"],
            "relation": "classification",
            "target_item_id": "Q11399",
            "action": "assert",
            "reason": "r",
        }

    def test_local_item_id_then_accepted(self):
        assert self._create({**ITEM, "item_id": "LOCAL:my-genre"}).status_code == status.HTTP_201_CREATED

    def test_tab_in_key_column_then_400(self):
        row = {"musicbrainz_genre_name": "rock\tx", "item_id": "Q11399", "is_default": "", "reason": "r"}

        assert self._create(row, "genre_disambiguation").status_code == status.HTTP_400_BAD_REQUEST

    def test_patch_key_to_existing_then_400(self):
        self._create(ITEM)
        other = self._create({**ITEM, "item_id": "Q999999992"}).json()["uuid"]

        response = self.api_client.patch(self._entry_url(other), {"row": {"item_id": ITEM["item_id"]}}, format="json")

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_patch_same_key_in_exclusive_list_then_200(self):
        uuid = self._create(ITEM).json()["uuid"]

        response = self.api_client.patch(self._entry_url(uuid), {"row": {"item_id": ITEM["item_id"]}}, format="json")

        assert response.status_code == status.HTTP_200_OK

    def test_non_admin_token_then_403(self):
        self.api_client.credentials(HTTP_AUTHORIZATION="Bearer some-token")
        with patch(VERIFY, return_value=VIEWER_CLAIMS):
            response = self.api_client.get(path=reverse("curation-lists"))

        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_non_dict_body_then_400(self):
        uuid = self._create(ITEM).json()["uuid"]

        post = self.api_client.post(path=self._entries_url(), data=[ITEM], format="json")
        patch_ = self.api_client.patch(self._entry_url(uuid), [ITEM], format="json")

        assert (post.status_code, patch_.status_code) == (status.HTTP_400_BAD_REQUEST, status.HTTP_400_BAD_REQUEST)

    def test_item_id_with_trailing_newline_or_non_ascii_digit_then_400(self):
        for item_id in ("Q123\n", "Q\u0661\u0662\u0663"):
            assert self._create({**ITEM, "item_id": item_id}).status_code == status.HTTP_400_BAD_REQUEST, item_id

    def test_key_longer_than_column_then_400(self):
        response = self._create({**ITEM, "item_id": "LOCAL:" + "a" * 600})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "512" in str(response.json())

    def test_genre_precedence_then_created(self):
        row = {"item_id": "Q101", "over_item_id": "Q102", "reason": "r"}

        response = self._create(row, "genre_precedence")

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["row"] == row

    def test_genre_precedence_invalid_names_then_400(self):
        invalid = (
            ("Q1", "q2"),
            ("Q1", "Q1"),
            ("", "Q2"),
            ("Q1 ", "Q2"),
            ("Q1", "ska"),
        )
        for winner, over in invalid:
            row = {"item_id": winner, "over_item_id": over, "reason": "r"}

            assert self._create(row, "genre_precedence").status_code == status.HTTP_400_BAD_REQUEST, row

    def _precedence(self, winner: str, over: str):
        row = {"item_id": winner, "over_item_id": over, "reason": "r"}
        return self._create(row, "genre_precedence")

    def test_genre_precedence_reversing_rule_then_400_naming_cycle(self):
        self._precedence("Q101", "Q102")

        response = self._precedence("Q102", "Q101")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Q102 over Q101 over Q102" in str(response.json())

    def test_genre_precedence_longer_cycle_then_400_naming_cycle(self):
        self._precedence("Q103", "Q104")
        self._precedence("Q104", "Q105")

        response = self._precedence("Q105", "Q103")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Q105 over Q103 over Q104 over Q105" in str(response.json())

    def test_genre_precedence_shared_loser_then_no_cycle(self):
        self._precedence("Q103", "Q105")
        self._precedence("Q104", "Q105")

        assert self._precedence("Q103", "Q104").status_code == status.HTTP_201_CREATED

    def test_genre_precedence_patch_into_cycle_then_400(self):
        self._precedence("Q103", "Q104")
        uuid = self._precedence("Q105", "Q106").json()["uuid"]
        url = self._entry_url(uuid, "genre_precedence")

        same = self.api_client.patch(url, {"row": {"reason": "r2"}}, format="json")
        cycle = self.api_client.patch(url, {"row": {"item_id": "Q104", "over_item_id": "Q103"}}, format="json")

        assert same.status_code == status.HTTP_200_OK
        assert cycle.status_code == status.HTTP_400_BAD_REQUEST

    def test_genre_precedence_upsert_into_cycle_then_invalid_row(self):
        self._precedence("Q107", "Q108")

        with self.assertRaises(InvalidRow) as raised:
            CurationEntry.objects.upsert("genre_precedence", {"item_id": "Q108", "over_item_id": "Q107", "reason": "r"})

        assert "Q108 over Q107 over Q108" in str(raised.exception.errors)

    @skipUnless(connection.vendor == "postgresql", "advisory locks are Postgres-only")
    def test_genre_precedence_create_then_write_lock_held_until_commit(self):
        def try_lock_from_other_connection() -> bool:
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [WRITE_LOCK_ID])
                    return cursor.fetchone()[0]
            finally:
                connection.close()

        self._precedence("Q101", "Q102")

        with ThreadPoolExecutor(max_workers=1) as executor:
            assert executor.submit(try_lock_from_other_connection).result() is False


class TestManualOverviewCreation(AppTestCase):
    _entries_url = TestCase._entries_url
    _entry_url = TestCase._entry_url
    _create = TestCase._create

    def _addition(self, item_id: str, is_overview: bool = True) -> CurationEntry:
        return CurationEntry.objects.create(
            list_name="genre_additions",
            key=item_id,
            values={
                "item_id": item_id,
                "is_overview": is_overview,
                "label": "music of X",
                "decision_id": f"d-{item_id}",
                "decision_source": "gold",
                "reason": "testing",
            },
            reason="testing",
        )

    def _declare(self, item_id: str, is_overview: bool):
        return self._create(
            {"item_id": item_id, "is_overview": is_overview, "label": "X", **PROVENANCE}, "genre_additions"
        )

    def _patch(self, entry: CurationEntry, row: dict):
        return self.api_client.patch(
            path=self._entry_url(entry.uuid, "genre_additions"), data={"row": row}, format="json"
        )

    def _counts(self) -> tuple[int, int]:
        return CurationEntry.objects.count(), HistoryEntry.objects.count()

    def _assert_refused(self, request, column: str) -> None:
        counts = self._counts()

        response = request()

        assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content
        assert "place_anchorings" in str(response.json())
        assert f"'{column}': " in str(response.json()["details"])
        assert self._counts() == counts

    def test_create_local_overview_then_rejected(self):
        self._assert_refused(lambda: self._declare("LOCAL:new", True), "is_overview")

    def test_create_wikidata_overview_then_rejected(self):
        self._assert_refused(lambda: self._declare("Q5", True), "is_overview")

    def test_create_reserved_region_id_then_rejected(self):
        self._assert_refused(lambda: self._declare("LOCAL:region-foo", True), "is_overview")
        self._assert_refused(lambda: self._declare("LOCAL:region-foo", False), "item_id")

    def test_create_reserved_identity_ids_then_rejected(self):
        for item_id in ("LOCAL:identity-franco-main", "LOCAL:intersection-france-franco-main"):
            self._assert_refused(lambda item_id=item_id: self._declare(item_id, False), "item_id")

    def test_flip_stored_genre_to_overview_then_rejected_and_unchanged(self):
        entry = self._addition("LOCAL:x", is_overview=False)

        self._assert_refused(lambda: self._patch(entry, {"is_overview": True}), "is_overview")

        entry.refresh_from_db()
        assert entry.values["is_overview"] is False

    def test_rename_stored_overview_to_new_key_then_rejected_and_unchanged(self):
        entry = self._addition("LOCAL:x")

        self._assert_refused(lambda: self._patch(entry, {"item_id": "LOCAL:y"}), "is_overview")

        entry.refresh_from_db()
        assert entry.key == "LOCAL:x"

    def test_edit_stored_overview_then_accepted(self):
        entry = self._addition("LOCAL:x")

        response = self._patch(entry, {"label": "music of Y", "reason": "better"})

        assert response.status_code == status.HTTP_200_OK, response.content

    def test_stored_overview_then_listed_exported_and_deletable(self):
        entry = self._addition("LOCAL:x")

        listed = self.api_client.get(path=self._entries_url("genre_additions")).json()
        export = self.api_client.get(path=reverse("curation-export")).json()
        deleted = self.api_client.delete(path=self._entry_url(entry.uuid, "genre_additions"))

        assert str(entry.uuid) in str(listed)
        assert "LOCAL:x" in str(export["genre_additions"])
        assert deleted.status_code == status.HTTP_204_NO_CONTENT

    def test_reclassify_new_local_id_then_rejected(self):
        self._assert_refused(
            lambda: self._create({"item_id": "LOCAL:x", "reason": "testing"}, "overview_reclassifications"), "item_id"
        )

    def test_reclassify_wikidata_item_then_accepted(self):
        response = self._create({"item_id": "Q5", "reason": "testing"}, "overview_reclassifications")

        assert response.status_code == status.HTTP_201_CREATED, response.content

    def test_create_ordinary_genre_then_accepted(self):
        assert self._declare("LOCAL:new", False).status_code == status.HTTP_201_CREATED

    def test_upsert_relabelling_stored_overview_then_updated(self):
        entry = self._addition("LOCAL:x")

        result = CurationEntry.objects.upsert("genre_additions", {**entry.row, "label": "music of Y"}, actor=None)

        assert result == "updated"


class TestEssentialSongsApply(AppTestCase):
    MB_A = "11111111-1111-4111-8111-111111111111"
    MB_B = "22222222-2222-4222-8222-222222222222"

    def setUp(self):
        super().setUp()
        self.genre = self.model_fixture_factory.create_genre("Rock", wikidata_id="Q999999991")
        self.other = self.model_fixture_factory.create_genre("Blues", wikidata_id="Q999999992")
        self.song_a = self._song("A", self.MB_A)
        self.song_b = self._song("B", self.MB_B)

    def _song(self, title: str, mb_id: str):
        return self.model_fixture_factory.create_song(title, self.genre, musicbrainz_recording_id=mb_id)

    def _row(self, item_id: str, mbid: str, position: int) -> dict:
        return {
            "item_id": item_id,
            "musicbrainz_recording_id": mbid,
            "position": str(position),
            "reason": "testing",
        }

    def _post(self, row: dict):
        url = reverse("curation-entries", kwargs={"list_name": "essential_songs"})
        return self.api_client.post(path=url, data={"row": row}, format="json")

    def _entry_url(self, entry) -> str:
        return reverse("curation-entry", kwargs={"list_name": "essential_songs", "uuid": entry["uuid"]})

    def _essential(self, genre) -> list[str]:
        return [str(s.musicbrainz_recording_id) for s in genre.essential_songs.order_by("genreessentialsong__position")]

    def test_post_after_admin_edit_of_local_genre_then_admin_song_kept(self):
        genre = self.model_fixture_factory.create_genre("Music of France", wikidata_id="LOCAL:region-france")
        response = self.api_client.put(
            reverse("genre-detail", kwargs={"pk": genre.uuid}),
            {"essentialSongs": [str(self.song_a.uuid)]},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK, response.content

        response = self._post(self._row("LOCAL:region-france", self.MB_B, 2))

        assert response.status_code == status.HTTP_201_CREATED, response.content
        assert self._essential(genre) == [self.MB_A, self.MB_B]

    def test_post_then_applied_in_position_order_without_lock(self):
        assert self._post(self._row("Q999999991", self.MB_A, 2)).status_code == status.HTTP_201_CREATED
        assert self._post(self._row("Q999999991", self.MB_B, 1)).status_code == status.HTTP_201_CREATED

        self.genre.refresh_from_db()
        assert self._essential(self.genre) == [self.MB_B, self.MB_A]
        assert not self.genre.is_manually_edited

    @skipUnless(connection.vendor == "postgresql", "advisory locks are Postgres-only")
    def test_post_then_write_lock_held_until_commit(self):
        # The apply rewrites the genre's through rows, so a POST must hold the curation write lock `check_edit`
        # takes: without it a concurrent apply on the same genre could hit the unique constraint. Only the lock is
        # observed here, not its order relative to the apply.
        def try_lock_from_other_connection() -> bool:
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [WRITE_LOCK_ID])
                    return cursor.fetchone()[0]
            finally:
                connection.close()

        assert self._post(self._row("Q999999991", self.MB_A, 1)).status_code == status.HTTP_201_CREATED

        with ThreadPoolExecutor(max_workers=1) as executor:
            assert executor.submit(try_lock_from_other_connection).result() is False

    def test_patch_then_applied_including_moved_item_id(self):
        entry = self._post(self._row("Q999999991", self.MB_A, 1)).json()

        url = self._entry_url(entry)
        response = self.api_client.patch(path=url, data={"row": {"item_id": "Q999999992"}}, format="json")

        assert response.status_code == status.HTTP_200_OK, response.content
        assert self._essential(self.genre) == []
        assert self._essential(self.other) == [self.MB_A]

    def test_delete_then_applied(self):
        entry = self._post(self._row("Q999999991", self.MB_A, 1)).json()

        response = self.api_client.delete(path=self._entry_url(entry))

        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert self._essential(self.genre) == []

    def test_unknown_genre_then_400_and_no_entry(self):
        response = self._post(self._row("Q999999999", self.MB_A, 1))

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not CurationEntry.objects.filter(list_name="essential_songs").exists()

    def test_unknown_mbid_then_400_and_no_entry(self):
        response = self._post(self._row("Q999999991", "33333333-3333-4333-8333-333333333333", 1))

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not CurationEntry.objects.filter(list_name="essential_songs").exists()
        assert self._essential(self.genre) == []

    def test_stale_rules_then_genre_stays_editable_and_stale_songs_are_skipped(self):
        stale_a, stale_b = (f"{n}{n}{n}{n}{n}{n}{n}{n}-4444-4444-8444-444444444444" for n in "56")
        for position, mbid in enumerate((stale_a, stale_b), start=1):
            CurationEntry.objects.create(
                list_name="essential_songs",
                key=f"Q999999991\t{mbid}",
                values={"position": str(position)},
                reason="stale",
            )

        added = self._post(self._row("Q999999991", self.MB_A, 3))
        assert added.status_code == status.HTTP_201_CREATED, added.content
        assert self._essential(self.genre) == [self.MB_A]

        stale_entry = CurationEntry.objects.get(list_name="essential_songs", key=f"Q999999991\t{stale_a}")
        response = self.api_client.delete(path=self._entry_url({"uuid": str(stale_entry.uuid)}))

        assert response.status_code == status.HTTP_204_NO_CONTENT, response.content
        assert self._essential(self.genre) == [self.MB_A]
