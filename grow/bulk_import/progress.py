import logging
import queue
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter
from typing import Any

from django.conf import settings
from django.db import OperationalError, connection
from django.utils import timezone
from psycopg import connect
from psycopg.types.json import Jsonb

from grow.bulk_import.ImportAttempt import ImportAttempt
from grow.bulk_import.step_budget import StepBudgetExceeded, is_statement_timeout

logger = logging.getLogger(__name__)
HEARTBEAT_SECONDS = 30
SAMPLE_RING = 20
TERMINAL_STATES = ("succeeded", "failed", "interrupted")
_current: ContextVar[ProgressReporter | None] = ContextVar("import_progress", default=None)


class ProgressReporter:
    """One connection, owned by one thread; no telemetry write joins the business transaction."""

    def __init__(self, attempt: ImportAttempt):
        self.attempt = attempt
        self.events: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=128)
        self.ready = threading.Event()
        self.error: Exception | None = None
        self.thread: threading.Thread | None = None
        self.threaded = settings.IMPORT_PROGRESS_THREADED and connection.vendor == "postgresql"
        self.db_params = connection.get_connection_params() if self.threaded else {}
        if self.threaded:
            self.db_params["connect_timeout"] = 5
        self.db = None
        self.commit_started: float | None = None
        self.watched: tuple[int, Any] | None = None
        # Written by the merge thread, read by the reporter thread: plain attribute reads are enough for telemetry.
        self.current_step: tuple[str, float, int | None] | None = None
        self.budgets: dict[str, int] = {}
        self.rows = 0
        self.samples: list[dict[str, Any]] = []
        self.last_sample_at = perf_counter()

    @property
    def last_sample(self) -> dict[str, Any] | None:
        return self.samples[-1] if self.samples else None

    def watch_backend(self, pid: int, backend_start) -> None:
        self.watched = (pid, backend_start)

    def arm_budgets(self, budgets: dict[str, int], rows: int) -> None:
        self.budgets, self.rows = budgets, rows

    def disarm_budgets(self) -> None:
        self.budgets = {}

    def start(self):
        if not self.threaded:
            return
        self.thread = threading.Thread(target=self._run, name=f"import-progress-{self.attempt.pk}", daemon=True)
        self.thread.start()
        self.ready.wait()
        if self.error is not None:
            self.thread.join()
            raise RuntimeError("could not initialize import progress connection") from self.error

    def _write(self, values):
        if self.db is None:
            ImportAttempt.objects.filter(pk=self.attempt.pk).exclude(state__in=TERMINAL_STATES).update(**values)
            return
        assignments, params = [], []
        for key, value in values.items():
            assignments.append(f'"{key}" = %s')
            params.append(Jsonb(value) if key in {"completed_steps", "result", "sql_samples"} else value)
        with self.db.cursor() as cursor:
            cursor.execute(
                f"UPDATE grow_import_attempt SET {', '.join(assignments)}"
                " WHERE id = %s AND state NOT IN ('succeeded', 'failed', 'interrupted')",
                [*params, self.attempt.pk],
            )

    def _run(self):
        db = None
        try:
            db = connect(**self.db_params, autocommit=True)
            self.db = db
            with db.cursor() as cursor:
                cursor.execute("SET statement_timeout = '5s'")
                cursor.execute("SET lock_timeout = '2s'")
                cursor.execute("SELECT 1 FROM grow_import_attempt WHERE id = %s", [self.attempt.pk])
                if cursor.fetchone() is None:
                    raise RuntimeError("import attempt must be committed before reporter startup")
            self.ready.set()
            while True:
                try:
                    event = self.events.get(timeout=self._interval())
                except queue.Empty:
                    event = {}
                if event is None:
                    break
                values = {**event, "heartbeat_at": timezone.now()}
                if self._sample(db):
                    values["sql_samples"] = self.samples
                self._write(values)
        except Exception as exc:
            self.error = exc
            logger.exception(
                "import run %s attempt %s progress reporter unavailable", self.attempt.run_id, self.attempt.attempt
            )
        finally:
            self.ready.set()
            if db is not None:
                db.close()

    def _interval(self) -> float:
        # A budgeted step is sampled several times before its budget fires, so a stall always leaves a sample.
        current = self.current_step
        if current is not None and current[2] is not None:
            return min(HEARTBEAT_SECONDS, current[2] / 4000)
        return HEARTBEAT_SECONDS

    def _sample(self, db) -> bool:
        """Records what the merge backend is doing, from the reporter's own connection so it survives a worker kill."""
        current = self.current_step
        if self.watched is None or current is None or perf_counter() - self.last_sample_at < self._interval():
            return False
        self.last_sample_at = perf_counter()
        label, started, budget_ms = current
        sample: dict[str, Any] = {
            "at": timezone.now().isoformat(),
            "step": label,
            "step_elapsed_s": round(perf_counter() - started, 1),
            "budget_s": budget_ms // 1000 if budget_ms is not None else None,
            "session_present": False,
            "state": None,
            "wait_event_type": None,
            "wait_event": None,
            "query_age_s": None,
            "blocker_pids": None,
            "query": None,
        }
        try:
            with db.cursor() as cursor:
                cursor.execute(
                    "SELECT state, wait_event_type, wait_event,"
                    " EXTRACT(EPOCH FROM clock_timestamp() - query_start), pg_blocking_pids(pid), left(query, 200)"
                    " FROM pg_stat_activity WHERE pid = %s AND backend_start = %s",
                    self.watched,
                )
                row = cursor.fetchone()
        except Exception:
            logger.warning("import run %s SQL sample unavailable", self.attempt.run_id, exc_info=True)
            return False
        if self.current_step is not current:
            return False  # The query may have observed rollback or the next step after this one ended.
        if row is not None:
            state, wait_type, wait_event, age, blockers, query = row
            sample.update(
                session_present=True,
                state=state,
                wait_event_type=wait_type,
                wait_event=wait_event,
                query_age_s=round(float(age), 1) if age is not None else None,
                blocker_pids=list(blockers),
                query=query,
            )
        self.samples = [*self.samples, sample][-SAMPLE_RING:]
        return True

    def publish(self, **values):
        if self.error is not None:
            return
        if not self.threaded:
            self._write({**values, "heartbeat_at": timezone.now()})
            return
        try:
            self.events.put_nowait(values)
        except queue.Full:
            # Losing telemetry must not roll back healthy business writes. The last heartbeat becomes stale.
            self.error = RuntimeError("import progress queue full")
            logger.error("import run %s progress queue full", self.attempt.run_id)

    def close(self):
        if self.thread is not None and self.thread.is_alive():
            while self.thread.is_alive():
                try:
                    self.events.put(None, timeout=1)
                    break
                except queue.Full:
                    continue
            self.thread.join()

    @contextmanager
    def step(self, label: str) -> Iterator[dict[str, Any]]:
        now = timezone.now()
        self.publish(step=label, step_started_at=now, last_progress_at=now)
        logger.info("import run=%s kind=%s mode=%s attempt=%s step=%s started", *self.identity, label)
        started = perf_counter()
        timing: dict[str, Any] = {"label": label, "rowcount": None}
        budget_ms = self.budgets.get(label) if connection.vendor == "postgresql" else None
        previous = None
        if budget_ms is not None:
            # Transaction-local, so it bounds every statement of the step (triggers and lock waits included).
            previous = self._set_statement_timeout(str(budget_ms))
        self.current_step = (label, started, budget_ms)
        try:
            yield timing
        except OperationalError as exc:
            if budget_ms is not None and is_statement_timeout(exc):
                raise StepBudgetExceeded(f"step={label} rows={self.rows} budget={budget_ms // 1000}s") from exc
            raise
        finally:
            self.current_step = None
        if previous is not None:
            self._set_statement_timeout(previous)
        timing["ms"] = int((perf_counter() - started) * 1000)
        self.attempt.completed_steps = [*self.attempt.completed_steps, timing]
        self.publish(completed_steps=self.attempt.completed_steps, last_progress_at=timezone.now())
        logger.info(
            "import run=%s kind=%s mode=%s attempt=%s step=%s rowcount=%s ms=%s",
            *self.identity,
            label,
            timing["rowcount"],
            timing["ms"],
        )

    @staticmethod
    def _set_statement_timeout(value: str) -> str:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_setting('statement_timeout'), set_config('statement_timeout', %s, true)", [value]
            )
            return cursor.fetchone()[0]

    @property
    def identity(self):
        return self.attempt.run_id, self.attempt.kind, self.attempt.mode, self.attempt.attempt


@contextmanager
def report_step(label: str) -> Iterator[dict[str, Any]]:
    reporter = _current.get()
    if reporter is None:
        yield {}
    else:
        with reporter.step(label) as timing:
            yield timing


def committing():
    reporter = _current.get()
    if reporter is not None:
        reporter.commit_started = perf_counter()
        logger.info("import run=%s kind=%s mode=%s attempt=%s step=commit started", *reporter.identity)
        reporter.publish(
            state=ImportAttempt.State.COMMITTING,
            step="commit",
            step_started_at=timezone.now(),
            last_progress_at=timezone.now(),
        )


def committed():
    reporter = _current.get()
    if reporter is not None and reporter.commit_started is not None:
        timing = {"label": "commit", "rowcount": None, "ms": int((perf_counter() - reporter.commit_started) * 1000)}
        reporter.attempt.completed_steps = [*reporter.attempt.completed_steps, timing]
        reporter.publish(completed_steps=reporter.attempt.completed_steps, last_progress_at=timezone.now())
        logger.info("import run=%s kind=%s mode=%s attempt=%s step=commit ms=%s", *reporter.identity, timing["ms"])


def activate(reporter: ProgressReporter):
    return _current.set(reporter)


def deactivate(token):
    _current.reset(token)
