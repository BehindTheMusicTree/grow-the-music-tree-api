from django.core.management.base import BaseCommand, CommandError

from grow.artist_selection_counts.projection import measure, rebuild
from grow.artist_selection_counts.verification import check


class Command(BaseCommand):
    help = (
        "Measure, verify or publish the artist selection counts (#857). Rebuilding blocks catalogue writes; "
        "until a rebuild succeeds, readers fall back to live counts."
    )

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument(
            "--measure", action="store_true", help="Time only the candidate query without taking the gate"
        )
        mode.add_argument("--check", action="store_true", help="Compare all buckets to source data without writing")
        mode.add_argument("--if-stale", action="store_true", help="Build if unpublished or the definition changed")
        mode.add_argument("--rebuild", action="store_true", help="Replace all buckets, including when repairing drift")
        parser.add_argument("--lock-timeout-ms", type=int, default=5000)

    def handle(self, *args, **options):
        if options["measure"]:
            return str(measure())
        if options["check"]:
            valid, report = check()
            if not valid:
                raise CommandError(report)
            return report
        return rebuild(if_stale=options["if_stale"], lock_timeout_ms=options["lock_timeout_ms"])
