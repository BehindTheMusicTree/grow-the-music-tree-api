import gzip
import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from the_music_tree_grow_contracts import (
    first_error,
    places_errors,
    region_map_graph_errors,
    region_map_index_errors,
)

from grow.bulk_import.analyze import analyze
from grow.bulk_import.lifecycle import execute_merge
from grow.bulk_import.progress import report_step
from grow.curation.origin_places import report_origin_places
from grow.curation.place_anchoring import load_place_graph, report_place_anchors
from grow.curation.rows import lock_writes
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.import_run.ImportRun import ImportRun
from grow.model.region_map.RegionMapFile import RegionMapFile
from grow.model.region_map.RegionMapPlace import RegionMapPlace
from grow.model.region_map.RegionMapSnapshot import RegionMapSnapshot
from grow.region_map.bulk_import.part_loader import SHA256
from grow.region_map.bulk_import.RegionMapFileStaging import RegionMapFileStaging
from grow.region_map.genre_lexicon import genre_item_ids

INDEX_PATH = "index.json"
# The generated client parses JSON numbers as IEEE doubles: wider integers would be silently rounded there.
JS_SAFE_INTEGER = 2**53 - 1
# Version 1 only: the attachable targets kept out of the map. Version 2 has no hidden regions.
HIDDEN_REGIONS_PATH = "hidden_regions.json"
# Curation-only too: the import signal for `CurationReviewItem`, never served, so it must not travel in the index.
OVERVIEW_ALERTS_PATH = "synthesized_overview_alerts.json"
# Every identifier accepted as a genre origin. Server-side only, like the alerts; optional in both versions.
PLACES_PATH = "places.json"
# Each file is checked against the contract schema of the same name (`the_music_tree_grow_contracts`), which also keeps the served index
# byte-for-byte within the strict client schema. Tradition genres come from the genealogy, not the genre trees, so grow
# has no `Genre` for them.
SCHEMA_NAMES_BY_VERSION = {
    1: {
        INDEX_PATH: "region_map",
        HIDDEN_REGIONS_PATH: "hidden_regions",
        OVERVIEW_ALERTS_PATH: "synthesized_overview_alerts",
    },
    2: {
        INDEX_PATH: "region_map_graph",
        OVERVIEW_ALERTS_PATH: "synthesized_overview_alerts",
    },
}
OPTIONAL_SCHEMA_NAMES = {PLACES_PATH: "places"}
LISTED_MAX = 20
_ALERT_PREFIX = "synthetic_overview_"


@dataclass(frozen=True)
class ValidatedDocuments:
    hashes: dict[str, str]
    index: dict[str, Any]
    hidden: list[dict[str, Any]] | None
    alerts: list[dict[str, Any]]
    places: dict[str, str] | None


def merge_region_map_import_run(
    run_id: int, user_id: int | None, record: bool, attempt_id: int | None = None
) -> dict[str, Any]:
    """
    Swaps in the committed run's region map index as the only snapshot, in one transaction. The geometry is not stored
    here: the index references the immutable tileset (`tileset`, a sha256) that the pipeline published to object storage
    before this commit, so clients flip between geometry and stats atomically with the index. The same goes for the
    optional `historicalTileset` of a version 2 index. An index identical to the
    latest snapshot's is recorded as skipped. The index's version (`schemaVersion`, absent for version 1) selects the
    file set: version 1 uploads the index, `hidden_regions.json` and the alerts; version 2 uploads the index and the alerts.
    Both may add `places.json`, which replaces the accepted genre origin places; without it they are cleared.
    """
    return execute_merge(run_id, attempt_id, RegionMapFileStaging, lambda: _merge(run_id, record))


def _listed(values: set[str]) -> str:
    return ", ".join(sorted(values)[:LISTED_MAX]) + (" …" if len(values) > LISTED_MAX else "")


def _staged_hashes(run_id: int) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path, sha256 in RegionMapFileStaging.objects.filter(run_id=run_id).values_list("path", "sha256"):
        if path in hashes:
            raise ValueError(f"import run {run_id} stages {path} twice")
        hashes[path] = sha256
    return hashes


def _staged_body(run_id: int, path: str) -> bytes:
    return bytes(RegionMapFileStaging.objects.get(run_id=run_id, path=path).body)


def _decode(run_id: int, path: str) -> Any:
    return json.loads(gzip.decompress(_staged_body(run_id, path)))


def _version(index: Any) -> int:
    if not isinstance(index, dict):
        raise ValueError(f"{INDEX_PATH} must be an object")
    if "schemaVersion" not in index:
        return 1
    version = index["schemaVersion"]
    # `bool` is an `int` in Python: a boolean is not a version.
    if type(version) is not int or version != 2:
        raise ValueError(f"{INDEX_PATH} has unsupported schemaVersion {version!r}")
    return version


def _unsafe_integers(value: Any, path: str) -> Iterator[str]:
    """Paths of the integers outside the JavaScript safe range. JSON Schema takes `2.0**53` as an integer too, and the
    generated client rejects it as well; booleans are not integers here."""
    if isinstance(value, bool):
        return
    if isinstance(value, int) or (isinstance(value, float) and value.is_integer()):
        if abs(value) > JS_SAFE_INTEGER:
            yield path
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _unsafe_integers(item, f"{path}.{key}")
    elif isinstance(value, list):
        for position, item in enumerate(value):
            yield from _unsafe_integers(item, f"{path}[{position}]")


def _validated_documents(run_id: int) -> ValidatedDocuments:
    """Decodes and checks the run's documents before any mutation. The version selects both the file set and the
    schemas; a malformed version 2 never falls back to version 1."""
    hashes = _staged_hashes(run_id)
    if INDEX_PATH not in hashes:
        raise ValueError(f"import run {run_id} must upload {INDEX_PATH}")
    index = _decode(run_id, INDEX_PATH)
    version = _version(index)
    required = SCHEMA_NAMES_BY_VERSION[version]
    if not required.keys() <= hashes.keys() <= required.keys() | OPTIONAL_SCHEMA_NAMES.keys():
        raise ValueError(
            f"import run {run_id} must upload {_listed(set(required))} for version {version}, "
            f"optionally {_listed(set(OPTIONAL_SCHEMA_NAMES))}, got {_listed(set(hashes))}"
        )
    schemas = required | {path: name for path, name in OPTIONAL_SCHEMA_NAMES.items() if path in hashes}
    places: dict[str, str] | None = None
    for path, name in schemas.items():
        document = index if path == INDEX_PATH else _decode(run_id, path)
        if error := first_error(name, document):
            raise ValueError(f"{path} violates its Gold schema: {error}")
        if path == PLACES_PATH:
            if errors := places_errors(document):
                raise ValueError(errors[0])
            places = {row["identifier"]: row["placeId"] for row in document["places"]}
    if version == 1:
        if errors := region_map_index_errors(index):
            raise ValueError(errors[0])
        hidden = _decode(run_id, HIDDEN_REGIONS_PATH)["regions"]
        _check_hidden_regions(index, hidden)
    else:
        if errors := region_map_graph_errors(index):
            raise ValueError(errors[0])
        if unsafe := next(_unsafe_integers(index, INDEX_PATH), None):
            raise ValueError(f"{unsafe} is outside the JavaScript safe integer range")
        hidden = None
    item_ids = genre_item_ids(index, include_traditions=False)
    if unknown := item_ids - set(Genre.objects.region_map_genres(item_ids).values_list("item_id", flat=True)):
        raise ValueError(f"region genres missing from grow: {_listed(unknown)}")
    alerts = _decode(run_id, OVERVIEW_ALERTS_PATH)["alerts"]
    return ValidatedDocuments(hashes=hashes, index=index, hidden=hidden, alerts=alerts, places=places)


def _replace_overview_alerts(alerts: list[dict[str, Any]]) -> None:
    CurationReviewItem.objects.filter(reason__in=CurationReviewItem.SYNTHETIC_OVERVIEW_REASONS).delete()
    CurationReviewItem.objects.bulk_create(
        [
            CurationReviewItem(
                column="item_id",
                item_id=alert["itemId"],
                reason=_ALERT_PREFIX + alert["reason"],
                target_item_id=alert["targetItemId"],
                evidence={key: alert[key] for key in ("regionId", "candidateItemIds") if key in alert},
            )
            for alert in alerts
        ]
    )


def _replace_places(places: dict[str, str] | None) -> None:
    wanted = places or {}
    if dict(RegionMapPlace.objects.values_list("identifier", "place_id")) == wanted:
        return
    RegionMapPlace.objects.all().delete()
    RegionMapPlace.objects.bulk_create(
        [RegionMapPlace(identifier=identifier, place_id=place_id) for identifier, place_id in wanted.items()],
        batch_size=5000,
    )
    analyze([RegionMapPlace])


def _check_hidden_regions(index: dict[str, Any], hidden: list[dict[str, Any]]) -> None:
    """Hidden regions are attachable targets kept out of the map: unique ids, never shadowing a drawn region."""
    region_ids = {region["id"] for region in index["regions"]}
    hidden_ids: set[str] = set()
    for region in hidden:
        if region["id"] in hidden_ids:
            raise ValueError(f"hidden region {region['id']} is listed twice")
        hidden_ids.add(region["id"])
    if both := hidden_ids & region_ids:
        raise ValueError(f"hidden regions are also drawn regions: {_listed(both)}")
    for region in hidden:
        parent = region["parentId"]
        if parent != "world" and parent not in region_ids | hidden_ids:
            raise ValueError(f"hidden region {region['id']} parentId {parent!r} is unknown")


def _merge(run_id: int, record: bool) -> dict[str, Any]:
    with report_step("validate_index"):
        documents = _validated_documents(run_id)
    index, hashes = documents.index, documents.hashes
    checksum = hashes[INDEX_PATH]
    # Version 1 keeps its hidden file; version 2 stores only the index. Alerts are never stored.
    stored_paths = [path for path in (INDEX_PATH, HIDDEN_REGIONS_PATH) if path in hashes]
    count = len(index["regions"])
    latest = RegionMapSnapshot.objects.first()
    stored = set(RegionMapFile.objects.values_list("sha256", flat=True))
    unchanged = latest is not None and latest.checksum == checksum and stored == {hashes[path] for path in stored_paths}
    with report_step("publish_snapshot"), transaction.atomic():
        # Curation writes wait on this lock; they validate against the snapshot and alerts published here.
        lock_writes(CurationEntry.objects.all())
        run = None
        if record:
            run = ImportRun.objects.create(
                kind=ImportRun.Kind.REGION_MAP, count=count, skipped_count=count if unchanged else None
            )
        _replace_overview_alerts(documents.alerts)
        # Before the unchanged return: the places can change while the index does not.
        _replace_places(documents.places)
        report_origin_places()
        if unchanged:
            return {"imported": 0, "skipped": count}
        files = [(hashes[path], _staged_body(run_id, path)) for path in stored_paths]
        RegionMapFile.objects.bulk_create(
            [RegionMapFile(sha256=sha, body=body, size=len(body)) for sha, body in files], ignore_conflicts=True
        )
        # Only the latest index is served; the tilesets it references are immutable and live in object storage.
        RegionMapSnapshot.objects.all().delete()
        RegionMapSnapshot.objects.create(checksum=checksum, import_run=run)
        RegionMapFile.objects.exclude(sha256__in=[sha for sha, _ in files]).delete()
        report_place_anchors(load_place_graph())
    return {"imported": count, "skipped": 0}
