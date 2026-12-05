"""Per-step time budgets for the merge, calibrated from the durations of recent succeeded attempts."""

from django.conf import settings
from django.db import OperationalError, models
from psycopg.errors import QueryCanceled

from grow.bulk_import.BulkImportDeletion import BulkImportDeletion
from grow.bulk_import.ImportAttempt import ImportAttempt
from grow.bulk_import.ImportPart import ImportPart

FLOOR_S = 600
MARGIN = 10
HISTORY = 5


class StepBudgetExceeded(Exception):
    """The message holds only the step label and numbers, so it is safe to expose as the attempt error."""


FINALIZE_ONLY_STEPS = {"invalidate_cache", "cleanup", "drop_staging"}


def input_rows(run_id: int) -> int:
    parts = ImportPart.objects.filter(run_id=run_id).aggregate(n=models.Sum("row_count"))["n"] or 0
    return parts + BulkImportDeletion.objects.filter(run_id=run_id).count()


def step_budgets(kind: str, mode: str, rows: int) -> dict[str, int]:
    """Budget in ms per step label; a label never seen in the history has none (only the django-q timeout bounds it)."""
    cap_s: float = settings.Q_CLUSTER["timeout"]
    worst_ms: dict[str, float] = {}
    history = ImportAttempt.objects.filter(
        kind=kind, mode=mode, state=ImportAttempt.State.SUCCEEDED, input_rows__isnull=False
    ).order_by("-finished_at", "-pk")[: HISTORY * 4]
    used = 0
    for past in history:
        # A finalize-only attempt (resumed after the receipt) ran no merge step: it must not take a window slot.
        if {step["label"] for step in past.completed_steps} <= FINALIZE_ONLY_STEPS:
            continue
        used += 1
        if used > HISTORY:
            break
        # Never scale a step below an observed absolute time: some costs follow table size, not input size.
        scale = max(1, rows / max(past.input_rows or 0, 1))
        for step in past.completed_steps:
            if step.get("ms") is None:
                continue
            worst_ms[step["label"]] = max(worst_ms.get(step["label"], 0), step["ms"] * scale)
    return {label: int(min(cap_s, max(FLOOR_S, MARGIN * ms / 1000)) * 1000) for label, ms in worst_ms.items()}


def is_statement_timeout(exc: BaseException) -> bool:
    """A statement_timeout cancel, not a user cancel (`pg_cancel_backend`)."""
    cause = exc.__cause__
    return (
        isinstance(exc, OperationalError)
        and isinstance(cause, QueryCanceled)
        and "statement timeout" in (cause.diag.message_primary or "")
    )
