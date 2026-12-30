import time
from collections.abc import Mapping, Sequence

from django.db.backends.utils import CursorWrapper

# Budget of a search's matching, shared by its reads.
STATEMENT_TIMEOUT_MS = 3000


class SearchBudget:
    """One deadline shared by a search's reads, which run in the cursor's transaction. The caller's first statement
    must set `statement_timeout` to STATEMENT_TIMEOUT_MS; a pathological query then ends in the 503 `query_timeout`
    instead of a stuck worker."""

    def __init__(self, cursor: CursorWrapper) -> None:
        self._cursor = cursor
        self._deadline = time.monotonic() + STATEMENT_TIMEOUT_MS / 1000
        self._statements = 0

    def run(self, sql: str, params: Mapping[str, object] | Sequence[object]) -> list[tuple]:
        if self._statements:
            # 0 would disable the timeout, so an exhausted budget leaves 1 ms.
            self._set_timeout(max(1, int((self._deadline - time.monotonic()) * 1000)))
        self._statements += 1
        self._cursor.execute(sql, params)
        return self._cursor.fetchall()

    def reset(self) -> None:
        """The fetch of the matched rows is not part of the budget: don't leave it what remained before the last read."""
        if self._statements > 1:
            self._set_timeout(STATEMENT_TIMEOUT_MS)

    def _set_timeout(self, timeout_ms: int) -> None:
        self._cursor.execute("SELECT set_config('statement_timeout', %s, true)", [str(timeout_ms)])
