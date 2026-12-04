from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from grow.bulk_import.ImportAttempt import ImportAttempt
from grow.bulk_import.step_budget import HISTORY, step_budgets

pytestmark = pytest.mark.django_db


def attempt(rows, steps, *, kind="songs", mode="delta", state="succeeded", finished_offset=0):
    return ImportAttempt.objects.create(
        run_id=ImportAttempt.objects.count() + 1,
        task_id="t",
        kind=kind,
        mode=mode,
        attempt=1,
        state=state,
        input_rows=rows,
        finished_at=timezone.now() + timedelta(seconds=finished_offset),
        completed_steps=[{"label": label, "rowcount": 1, "ms": ms} for label, ms in steps],
    )


def test_no_history_means_no_budget():
    assert step_budgets("songs", "delta", 100) == {}


def test_margin_over_the_observed_time():
    attempt(1000, [("merge", 120_000)])
    assert step_budgets("songs", "delta", 1000) == {"merge": 1_200_000}


def test_floor_applies_to_fast_steps():
    attempt(1000, [("tiny", 100)])
    assert step_budgets("songs", "delta", 1000) == {"tiny": 600_000}


def test_scales_with_a_bigger_input_but_never_below_the_observed_time():
    attempt(1000, [("merge", 120_000)])
    assert step_budgets("songs", "delta", 3000)["merge"] == 3_600_000
    assert step_budgets("songs", "delta", 10)["merge"] == 1_200_000


def test_zero_row_history_does_not_divide_by_zero():
    attempt(0, [("merge", 120_000)])
    assert step_budgets("songs", "delta", 5)["merge"] == 6_000_000


def test_capped_at_the_queue_timeout():
    attempt(1, [("merge", 10_000_000)])
    assert step_budgets("songs", "delta", 1)["merge"] == 28_800_000


def test_max_over_history_and_duplicate_labels():
    attempt(1000, [("a", 100_000), ("a", 200_000)], finished_offset=-10)
    attempt(1000, [("a", 150_000)])
    assert step_budgets("songs", "delta", 1000)["a"] == 2_000_000


def test_only_succeeded_same_kind_mode_with_rows():
    attempt(1000, [("x", 500_000)], state="failed")
    attempt(1000, [("x", 500_000)], kind="artists")
    attempt(1000, [("x", 500_000)], mode="full")
    attempt(None, [("x", 500_000)])
    assert step_budgets("songs", "delta", 1000) == {}


def test_only_the_last_attempts_count():
    attempt(1000, [("old", 500_000)], finished_offset=-100)
    for i in range(HISTORY):
        attempt(1000, [("new", 100_000)], finished_offset=-i)
    assert set(step_budgets("songs", "delta", 1000)) == {"new"}


def test_floor_is_patchable():
    attempt(1, [("tiny", 10)])
    with patch("grow.bulk_import.step_budget.FLOOR_S", 1):
        assert step_budgets("songs", "delta", 1) == {"tiny": 1000}


def test_finalize_only_attempts_do_not_take_history_slots():
    attempt(1000, [("merge", 100_000)], finished_offset=-100)
    for i in range(HISTORY):
        attempt(1000, [("cleanup", 10)], finished_offset=-i)
    assert "merge" in step_budgets("songs", "delta", 1000)
