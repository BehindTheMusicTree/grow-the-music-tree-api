import json
import sys
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from grow.reference.errors import ReferenceInvalid, ReferenceRefused
from grow.reference.seed import SeedRefused, seed_places


class Command(BaseCommand):
    help = "Publish the places of a pipeline `place_reference` document as a region edition, only its differences."

    def add_arguments(self, parser):
        parser.add_argument("path", help="The document, or - to read standard input.")
        parser.add_argument("--dry-run", action="store_true", help="Check and count the differences, write nothing.")
        parser.add_argument(
            "--decisions",
            type=Path,
            help="JSON file of redirects and retirements by ID; a redirect names its operation, rename or merge.",
        )
        parser.add_argument("--restore", action="append", default=[], help="Restore a redirected ID in the document.")
        parser.add_argument("--retire-missing", help="Retire missing, unaliased places with this reason (not splits).")

    def handle(self, *args, path: str, dry_run: bool, **options) -> None:
        try:
            document = json.loads(sys.stdin.buffer.read() if path == "-" else Path(path).read_bytes())
            decision_path = options["decisions"]
            decisions = json.loads(Path(decision_path).read_bytes()) if decision_path is not None else {}
        except (OSError, ValueError) as e:
            raise CommandError(str(e)) from e
        if not isinstance(decisions, dict):
            raise CommandError("decisions must be an object keyed by place ID")
        try:
            report = seed_places(
                document,
                dry_run=dry_run,
                decisions=decisions,
                restore=frozenset(options["restore"]),
                retire_missing=options["retire_missing"],
            )
        except SeedRefused as e:
            raise CommandError("\n".join(e.errors)) from e
        except ReferenceInvalid as e:
            lines = [f"{p.object_id}: {p.code} {json.dumps(p.details, sort_keys=True)}" for p in e.problems]
            raise CommandError("\n".join(lines)) from e
        except ReferenceRefused as e:
            raise CommandError(str(e.code)) from e
        for skipped in document["report"]["skipped"]:
            self.stdout.write(f"skipped {skipped['placeId']}: {skipped['code']} {', '.join(skipped['targets'])}")
        for notice in report.notices:
            self.stdout.write(notice)
        self.stdout.write(
            f"{report.created} created, {report.updated} updated, {report.redirected} redirected, {report.retired} retired, "
            f"{report.unchanged} unchanged"
        )
        if dry_run:
            self.stdout.write("dry run: nothing written")
        elif report.edition is None:
            self.stdout.write("no difference: no new edition")
        else:
            self.stdout.write(f"published region edition {report.edition}")
