import json

from django.core.management.base import BaseCommand
from django.utils import timezone
from django_q.brokers import get_broker
from django_q.conf import Conf
from django_q.status import Stat

SCHEMA = "grow-queue-status/1"


def _cluster(stat: Stat, now) -> dict:
    # Without a working Queue.qsize (Conf.QSIZE false), django-q reports 0 for both sizes: unknown, not empty.
    measured = bool(Conf.QSIZE)
    return {
        "id": stat.cluster_id,
        "host": stat.host,
        "status": stat.status,
        "age_s": round((now - stat.timestamp).total_seconds(), 1),
        "uptime_s": round(stat.uptime(), 1),
        "workers": len(stat.workers),
        "monitor": bool(stat.monitor),
        "pusher": bool(stat.pusher),
        "task_q": stat.task_q_size if measured else None,
        "done_q": stat.done_q_size if measured else None,
        "reincarnations": stat.reincarnations,
    }


class Command(BaseCommand):
    help = "Print one JSON line with the django-q queue depth and live clusters (read-only)."

    def handle(self, *args, **options):
        now = timezone.now()
        # Only class names are reported: an exception message can contain the Redis URL.
        broker = {"queued": None, "error": None}
        try:
            broker["queued"] = get_broker().queue_size()
        except Exception as exc:
            broker["error"] = type(exc).__name__
        # Stat keys expire 3 s after a cluster's last cycle: [] means no cluster runs, None means unknown.
        clusters, clusters_error = None, None
        try:
            clusters = [_cluster(stat, now) for stat in Stat.get_all()]
        except Exception as exc:
            clusters_error = type(exc).__name__
        report = {
            "schema": SCHEMA,
            "generated_at": now.isoformat(),
            "broker": broker,
            "clusters": clusters,
            "clusters_error": clusters_error,
        }
        self.stdout.write(json.dumps(report))
