import hashlib
from typing import IO

from django.db import models
from rest_framework.exceptions import ValidationError

from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.bulk_import.ImportPart import ImportPart


def record_part(*, run: BulkImportRun, stream: str, part: int, count: int, body: IO[bytes]) -> None:
    """Call under the run lock, in the transaction that replaced this staging part."""
    body.seek(0)
    digest = hashlib.file_digest(body, "sha256").hexdigest()
    ImportPart.objects.update_or_create(
        run=run, stream=stream, part=part, defaults={"row_count": count, "sha256": digest}
    )


INCOMPLETE = "Import parts are incomplete; upload every declared part before committing"
CHANGED = "Staged parts were lost or changed; upload the declared parts again"

Streams = dict[str, tuple[type[models.Model], int]]


class StagedPartsChanged(ValidationError):
    """Staged rows no longer match their upload receipts; the parts must be uploaded again."""


def require_complete_receipts(run: BulkImportRun, streams: Streams) -> dict[str, dict[int, int]]:
    """Check the logged upload receipts only (cheap, no staging read); return the row count per stream and part."""
    receipts: dict[str, dict[int, int]] = {stream: {} for stream in streams}
    for receipt in run.parts.all():
        if receipt.stream not in streams or not 0 <= receipt.part < streams[receipt.stream][1]:
            raise ValidationError(INCOMPLETE)
        receipts[receipt.stream][receipt.part] = receipt.row_count
    if any(len(receipts[stream]) != count for stream, (_, count) in streams.items()):
        raise ValidationError(INCOMPLETE)
    return receipts


def require_staged_parts_present(run: BulkImportRun, streams: Streams) -> None:
    """Cheap commit-time guard: every nonempty receipt still has staged rows, one index probe per part.

    A PostgreSQL crash truncates unlogged tables while the receipts remain; this catches it without
    counting the run's rows, which a full songs run (about 30M rows per stream) cannot do within the web
    statement_timeout (#721). The exact per-part count runs in the merge worker (`require_complete_parts`).
    """
    receipts = require_complete_receipts(run, streams)
    for stream, (model, _) in streams.items():
        rows = model._default_manager.filter(run_id=run.pk)
        if any(count > 0 and not rows.filter(part=part).exists() for part, count in receipts[stream].items()):
            raise ValidationError({stream: CHANGED})


def require_complete_parts(run: BulkImportRun, streams: Streams) -> None:
    """Validate both the logged upload receipt and the exact staging contents before publication.

    A PostgreSQL crash truncates unlogged tables, while the receipts remain. An empty uploaded
    part is valid; a part whose nonempty staging rows disappeared must be uploaded again. This counts
    every staged row of the run: call it from the merge worker, not from a web request.
    """
    receipts = require_complete_receipts(run, streams)
    for stream, (model, _) in streams.items():
        staged = dict(
            model._default_manager.filter(run_id=run.pk)
            .values("part")
            .annotate(count=models.Count("pk"))
            .values_list("part", "count")
        )
        if any(staged.get(part, 0) != count for part, count in receipts[stream].items()) or (
            staged.keys() - receipts[stream].keys()
        ):
            raise StagedPartsChanged({stream: CHANGED})
