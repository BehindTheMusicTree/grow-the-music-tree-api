import json
import uuid
from datetime import timedelta
from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.core.signing import dumps
from django.test import SimpleTestCase
from django.utils import timezone, translation
from django_q.conf import Conf
from django_q.signing import PickleSerializer, SignedPackage
from django_q.status import Stat
from redis.exceptions import ConnectionError as RedisConnectionError

COMMAND = "grow.management.commands.queue_status"
# The types a live sentinel stores: a UUID id and a lazy translation status, neither JSON serializable as is.
CLUSTER_ID = uuid.UUID("0f8e4b4e-5c1d-4f39-9a51-2d7c1e6b9a10")
TOP_KEYS = {"schema", "generated_at", "broker", "clusters", "clusters_unreadable", "clusters_error"}
CLUSTER_KEYS = {
    "id",
    "host",
    "status",
    "age_s",
    "uptime_s",
    "workers",
    "monitor",
    "pusher",
    "task_q",
    "done_q",
    "reincarnations",
}


def run(broker: MagicMock) -> tuple[dict, str]:
    out = StringIO()
    with patch(f"{COMMAND}.get_broker", return_value=broker):
        call_command("queue_status", stdout=out)
    raw = out.getvalue()
    assert raw.count("\n") == 1
    data = json.loads(raw)
    assert set(data) == TOP_KEYS
    assert data["schema"] == "grow-queue-status/1"
    return data, raw


def fake_broker(queued: int, packs: list | None = None) -> MagicMock:
    return MagicMock(queue_size=MagicMock(return_value=queued), get_stats=MagicMock(return_value=packs))


def signed_stat(monitor: int = 12, pusher: int = 13, workers: tuple = (11,), **extra) -> bytes:
    """A cluster report as the sentinel saves it: a pickled Stat, signed with the project key."""
    stat = Stat.__new__(Stat)
    now = timezone.now()
    stat.__dict__.update(
        broker=None,
        cluster_id=CLUSTER_ID,
        host="web",
        status=Conf.IDLE,
        timestamp=now - timedelta(seconds=1),
        tob=now - timedelta(seconds=42),
        workers=list(workers),
        monitor=monitor,
        pusher=pusher,
        task_q_size=0,
        done_q_size=1,
        reincarnations=2,
        pid=10,
        sentinel=10,
    )
    stat.__dict__.update(extra)
    return SignedPackage.dumps(stat, True).encode()


class TestQueueStatus(SimpleTestCase):
    def test_idle(self):
        broker = fake_broker(0, [signed_stat()])
        data, _ = run(broker)
        assert data["broker"] == {"queued": 0, "error": None}
        assert data["clusters_unreadable"] == 0
        assert data["clusters_error"] is None
        (cluster,) = data["clusters"]
        assert set(cluster) == CLUSTER_KEYS
        assert cluster["id"] == str(CLUSTER_ID)
        assert cluster["host"] == "web"
        assert cluster["status"] == "Idle"
        assert 1.0 <= cluster["age_s"] < 5
        assert cluster["uptime_s"] >= 42
        assert (cluster["workers"], cluster["monitor"], cluster["pusher"]) == (1, True, True)
        assert (cluster["task_q"], cluster["done_q"], cluster["reincarnations"]) == (0, 1, 2)
        broker.dequeue.assert_not_called()
        broker.purge_queue.assert_not_called()

    def test_status_is_the_english_name_whatever_the_locale(self):
        with translation.override("fr"):
            data, _ = run(fake_broker(0, [signed_stat(status=Conf.STOPPING)]))
        assert data["clusters"][0]["status"] == "Stopping"

    def test_cluster_without_monitor_pusher_or_workers(self):
        data, _ = run(fake_broker(0, [signed_stat(monitor=0, pusher=0, workers=())]))
        (cluster,) = data["clusters"]
        assert (cluster["workers"], cluster["monitor"], cluster["pusher"]) == (0, False, False)

    def test_report_newer_than_command_clock_has_zero_age(self):
        future = signed_stat(timestamp=timezone.now() + timedelta(seconds=5))
        data, _ = run(fake_broker(0, [future]))
        assert data["clusters"][0]["age_s"] == 0.0

    def test_unmeasured_internal_queues_are_null(self):
        with patch(f"{COMMAND}.Conf.QSIZE", False):
            data, _ = run(fake_broker(0, [signed_stat()]))
        assert data["clusters"][0]["task_q"] is None
        assert data["clusters"][0]["done_q"] is None

    def test_backlog_without_cluster(self):
        data, _ = run(fake_broker(3, None))  # the Redis broker returns None when no stat key matches
        assert data["broker"] == {"queued": 3, "error": None}
        assert data["clusters"] == []
        assert data["clusters_unreadable"] == 0
        assert data["clusters_error"] is None

    def test_expired_report_is_absent_and_foreign_reports_are_counted(self):
        other_key = dumps(b"x", key="another-secret", salt=Conf.PREFIX, serializer=PickleSerializer).encode()
        other_prefix = dumps(b"x", key=Conf.SECRET_KEY, salt="another-prefix", serializer=PickleSerializer).encode()
        data, _ = run(fake_broker(0, [None, other_key, other_prefix, signed_stat()]))
        assert [cluster["id"] for cluster in data["clusters"]] == [str(CLUSTER_ID)]
        assert data["clusters_unreadable"] == 2

    def test_report_lacking_a_field_is_counted_without_hiding_others(self):
        old = Stat.__new__(Stat)
        old.__dict__.update(broker=None, cluster_id="old")
        data, _ = run(fake_broker(0, [SignedPackage.dumps(old, True).encode(), signed_stat()]))
        assert [cluster["id"] for cluster in data["clusters"]] == [str(CLUSTER_ID)]
        assert data["clusters_unreadable"] == 1
        assert data["clusters_error"] is None

    def test_redis_down_reports_class_names_only(self):
        # The Redis client connects lazily: an outage surfaces on the first command, not in get_broker().
        error = RedisConnectionError("redis://:secret@host:6379/0 refused")
        down = MagicMock(queue_size=MagicMock(side_effect=error), get_stats=MagicMock(side_effect=error))
        data, raw = run(down)
        assert data["broker"] == {"queued": None, "error": "ConnectionError"}
        assert data["clusters"] is None
        assert data["clusters_unreadable"] is None
        assert data["clusters_error"] == "ConnectionError"
        assert "secret" not in raw

    def test_broker_construction_failure_is_reported_for_both(self):
        out = StringIO()
        with patch(f"{COMMAND}.get_broker", side_effect=ValueError("redis://:secret@host")):
            call_command("queue_status", stdout=out)
        data = json.loads(out.getvalue())
        assert data["broker"] == {"queued": None, "error": "ValueError"}
        assert data["clusters"] is None
        assert data["clusters_error"] == "ValueError"
        assert "secret" not in out.getvalue()
