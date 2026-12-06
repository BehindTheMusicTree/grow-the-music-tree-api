import json
from datetime import datetime

from django.core.management.base import BaseCommand
from django.utils import timezone
from django_q.brokers import Broker, get_broker
from django_q.conf import Conf
from django_q.signing import BadSignature, SignedPackage
from django_q.status import Stat

SCHEMA = "grow-queue-status/1"


def _cluster(stat: Stat, now: datetime) -> dict:
    # Without a working Queue.qsize (Conf.QSIZE false), django-q reports 0 for both sizes: unknown, not empty.
    measured = bool(Conf.QSIZE)
    return {
        "id": stat.cluster_id,
        "host": stat.host,
        "status": stat.status,
        # The report comes from another process clock and may land after `now`.
        "age_s": max(0.0, round((now - stat.timestamp).total_seconds(), 1)),
        "uptime_s": round(stat.uptime(), 1),
        "workers": len(stat.workers),
        "monitor": bool(stat.monitor),
        "pusher": bool(stat.pusher),
        "task_q": stat.task_q_size if measured else None,
        "done_q": stat.done_q_size if measured else None,
        "reincarnations": stat.reincarnations,
    }


def _read_stats(broker: Broker) -> tuple[list[Stat], int]:
    """Like `Stat.get_all`, but counts the reports it cannot verify instead of hiding them as absent clusters."""
    stats, unreadable = [], 0
    for pack in broker.get_stats(f"{Conf.Q_STAT}:*") or []:
        if pack is None:
            continue  # the key expired between KEYS and MGET: that cluster stopped
        try:
            stats.append(SignedPackage.loads(pack))
        except BadSignature:
            unreadable += 1  # signed with another SECRET_KEY or prefix, e.g. a cluster from another deploy
    return stats, unreadable


class Command(BaseCommand):
    help = "Print one JSON line with the django-q queue depth and live clusters (read-only)."

    def handle(self, *args, **options):
        now = timezone.now()
        # Only class names are reported: an exception message can contain the Redis URL.
        broker = {"queued": None, "error": None}
        clusters, unreadable, clusters_error = None, None, None
        try:
            connection = get_broker()
        except Exception as exc:
            broker["error"] = clusters_error = type(exc).__name__
        else:
            try:
                broker["queued"] = connection.queue_size()
            except Exception as exc:
                broker["error"] = type(exc).__name__
            # Stat keys expire 3 s after a cluster's last cycle: [] means no cluster runs, None means unknown.
            try:
                stats, unreadable = _read_stats(connection)
                clusters = [_cluster(stat, now) for stat in stats]
            except Exception as exc:
                clusters, unreadable, clusters_error = None, None, type(exc).__name__
        report = {
            "schema": SCHEMA,
            "generated_at": now.isoformat(),
            "broker": broker,
            "clusters": clusters,
            "clusters_unreadable": unreadable,
            "clusters_error": clusters_error,
        }
        self.stdout.write(json.dumps(report))
