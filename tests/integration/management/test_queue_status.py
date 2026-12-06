import json
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import SimpleTestCase
from django.utils import timezone
from redis.exceptions import ConnectionError as RedisConnectionError

COMMAND = "grow.management.commands.queue_status"


def run() -> tuple[dict, str]:
    out = StringIO()
    call_command("queue_status", stdout=out)
    raw = out.getvalue()
    assert raw.count("\n") == 1
    return json.loads(raw), raw


def broker(queued: int) -> MagicMock:
    return MagicMock(queue_size=MagicMock(return_value=queued))


def stat() -> SimpleNamespace:
    return SimpleNamespace(
        cluster_id="abc",
        host="web",
        status="Working",
        timestamp=timezone.now(),
        uptime=lambda: 42.0,
        workers=[11],
        monitor=12,
        pusher=13,
        task_q_size=0,
        done_q_size=1,
        reincarnations=2,
    )


class TestQueueStatus(SimpleTestCase):
    def test_idle(self):
        with patch(f"{COMMAND}.get_broker", return_value=broker(0)), patch(f"{COMMAND}.Stat.get_all", return_value=[]):
            data, _ = run()
        assert data["schema"] == "grow-queue-status/1"
        assert data["broker"] == {"queued": 0, "error": None}
        assert data["clusters"] == []
        assert data["clusters_error"] is None

    def test_running_cluster(self):
        with (
            patch(f"{COMMAND}.get_broker", return_value=broker(1)),
            patch(f"{COMMAND}.Stat.get_all", return_value=[stat()]),
        ):
            data, _ = run()
        cluster = data["clusters"][0]
        assert cluster["id"] == "abc"
        assert cluster["status"] == "Working"
        assert cluster["uptime_s"] == 42.0
        assert cluster["workers"] == 1
        assert cluster["monitor"] is True
        assert cluster["pusher"] is True
        assert cluster["reincarnations"] == 2
        assert cluster["age_s"] >= 0

    def test_unmeasured_internal_queues_are_null(self):
        with (
            patch(f"{COMMAND}.get_broker", return_value=broker(0)),
            patch(f"{COMMAND}.Stat.get_all", return_value=[stat()]),
            patch(f"{COMMAND}.Conf.QSIZE", False),
        ):
            data, _ = run()
        assert data["clusters"][0]["task_q"] is None
        assert data["clusters"][0]["done_q"] is None

    def test_backlog_without_cluster(self):
        with patch(f"{COMMAND}.get_broker", return_value=broker(3)), patch(f"{COMMAND}.Stat.get_all", return_value=[]):
            data, _ = run()
        assert data["broker"]["queued"] == 3
        assert data["clusters"] == []

    def test_redis_down_reports_class_names_only(self):
        # The Redis client connects lazily: an outage surfaces on the first command, not in get_broker().
        error = RedisConnectionError("redis://:secret@host:6379/0 refused")
        down = MagicMock(queue_size=MagicMock(side_effect=error))
        with patch(f"{COMMAND}.get_broker", return_value=down), patch(f"{COMMAND}.Stat.get_all", side_effect=error):
            data, raw = run()
        assert data["broker"] == {"queued": None, "error": "ConnectionError"}
        assert data["clusters"] is None
        assert data["clusters_error"] == "ConnectionError"
        assert "secret" not in raw
