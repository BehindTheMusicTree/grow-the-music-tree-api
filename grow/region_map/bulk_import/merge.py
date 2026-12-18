import gzip
import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from the_music_tree_grow_contracts import first_error, region_map_graph_errors

from grow.bulk_import.lifecycle import execute_merge
from grow.bulk_import.progress import report_step
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.import_run.ImportRun import ImportRun
from grow.model.region_map.RegionMapFile import RegionMapFile
from grow.model.region_map.RegionMapSnapshot import RegionMapSnapshot
from grow.region_map.bulk_import.part_loader import SHA256
from grow.region_map.bulk_import.RegionMapFileStaging import RegionMapFileStaging
from grow.region_map.genre_lexicon import genre_item_ids

INDEX_PATH = "index.json"
SCHEMA_VERSION = 2
# The generated client parses JSON numbers as IEEE doubles: wider integers would be silently rounded there.
JS_SAFE_INTEGER = 2**53 - 1
# Curation-only too: the import signal for `CurationReviewItem`, never served, so it must not travel in the index.
OVERVIEW_ALERTS_PATH = "synthesized_overview_alerts.json"
# Each file is checked against the contract schema of the same name (`the_music_tree_grow_contracts`), which also keeps the served index
# byte-for-byte within the strict client schema. Tradition genres come from the genealogy, not the genre trees, so grow
# has no `Genre` for them.
SCHEMA_NAMES = {
    INDEX_PATH: "region_map_graph",
    OVERVIEW_ALERTS_PATH: "synthesized_overview_alerts",
}
LISTED_MAX = 20
_ALERT_PREFIX = "synthetic_overview_"


@dataclass(frozen=True)
class ValidatedDocuments:
    hashes: dict[str, str]
    index: dict[str, Any]
    alerts: list[dict[str, Any]]


def merge_region_map_import_run(
    run_id: int, user_id: int | None, record: bool, attempt_id: int | None = None
) -> dict[str, Any]:
    """
    Swaps in the committed run's region map index as the only snapshot, in one transaction. The geometry is not stored
    here: the index references the immutable tileset (`tileset`, a sha256) that the pipeline published to object storage
    before this commit, so clients flip between geometry and stats atomically with the index. An index identical to the
    latest snapshot's is recorded as skipped. The run uploads the index and the alerts, nothing else.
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


def _check_version(index: Any) -> None:
    if not isinstance(index, dict):
        raise ValueError(f"{INDEX_PATH} must be an object")
    if "schemaVersion" not in index:
        raise ValueError(f"{INDEX_PATH} has no schemaVersion; only version {SCHEMA_VERSION} is accepted")
    version = index["schemaVersion"]
    # `bool` is an `int` in Python: a boolean is not a version.
    if type(version) is not int or version != SCHEMA_VERSION:
        raise ValueError(
            f"{INDEX_PATH} has unsupported schemaVersion {version!r}; only version {SCHEMA_VERSION} is accepted"
        )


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
    """Decodes and checks the run's documents before any mutation."""
    hashes = _staged_hashes(run_id)
    if INDEX_PATH not in hashes:
        raise ValueError(f"import run {run_id} must upload {INDEX_PATH}")
    index = _decode(run_id, INDEX_PATH)
    _check_version(index)
    if hashes.keys() != SCHEMA_NAMES.keys():
        raise ValueError(
            f"import run {run_id} must upload exactly {_listed(set(SCHEMA_NAMES))}, got {_listed(set(hashes))}"
        )
    for path, name in SCHEMA_NAMES.items():
        document = index if path == INDEX_PATH else _decode(run_id, path)
        if error := first_error(name, document):
            raise ValueError(f"{path} violates its Gold schema: {error}")
    if errors := region_map_graph_errors(index):
        raise ValueError(errors[0])
    if unsafe := next(_unsafe_integers(index, INDEX_PATH), None):
        raise ValueError(f"{unsafe} is outside the JavaScript safe integer range")
    item_ids = genre_item_ids(index, include_traditions=False)
    if unknown := item_ids - set(Genre.objects.region_map_genres(item_ids).values_list("item_id", flat=True)):
        raise ValueError(f"region genres missing from grow: {_listed(unknown)}")
    alerts = _decode(run_id, OVERVIEW_ALERTS_PATH)["alerts"]
    return ValidatedDocuments(hashes=hashes, index=index, alerts=alerts)


def _replace_overview_alerts(alerts: list[dict[str, Any]]) -> None:
    CurationReviewItem.objects.filter(reason__in=CurationReviewItem.SYNTHETIC_OVERVIEW_REASONS).delete()
    CurationReviewItem.objects.bulk_create(
        [
            CurationReviewItem(
                column="item_id",
                item_id=alert["itemId"],
                reason=_ALERT_PREFIX + alert["reason"],
                target_item_id=alert["targetItemId"],
                evidence={"regionId": alert["regionId"]},
            )
            for alert in alerts
        ]
    )


def _merge(run_id: int, record: bool) -> dict[str, Any]:
    with report_step("validate_index"):
        documents = _validated_documents(run_id)
    # Only the index is stored: the alerts are never served.
    checksum = documents.hashes[INDEX_PATH]
    count = len(documents.index["regions"])
    latest = RegionMapSnapshot.objects.first()
    stored = set(RegionMapFile.objects.values_list("sha256", flat=True))
    unchanged = latest is not None and latest.checksum == checksum and stored == {checksum}
    with report_step("publish_snapshot"), transaction.atomic():
        run = None
        if record:
            run = ImportRun.objects.create(
                kind=ImportRun.Kind.REGION_MAP, count=count, skipped_count=count if unchanged else None
            )
        _replace_overview_alerts(documents.alerts)
        if unchanged:
            return {"imported": 0, "skipped": count}
        body = _staged_body(run_id, INDEX_PATH)
        RegionMapFile.objects.bulk_create(
            [RegionMapFile(sha256=checksum, body=body, size=len(body))], ignore_conflicts=True
        )
        # Only the latest index is served; the tilesets it references are immutable and live in object storage.
        RegionMapSnapshot.objects.all().delete()
        RegionMapSnapshot.objects.create(checksum=checksum, import_run=run)
        RegionMapFile.objects.exclude(sha256=checksum).delete()
    return {"imported": count, "skipped": 0}
