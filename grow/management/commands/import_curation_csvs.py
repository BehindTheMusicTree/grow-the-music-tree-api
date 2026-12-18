from functools import partial
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from grow.curation.edges import upsert_edge_row
from grow.curation.rows import import_csv_dir
from grow.curation.rule_set import find_stored_violations
from grow.genre_music.source_gate import lock_catalogue_sources
from grow.model.curation.CurationEntry import CurationEntry


class Command(BaseCommand):
    help = "Upsert every curation list from the <list_name>.csv files in a directory."

    def add_arguments(self, parser):
        parser.add_argument("directory", type=Path)

    def handle(self, *args, directory: Path, **options) -> None:
        try:
            with transaction.atomic():
                # Earlier lists can already hold the curation lock when label overrides are processed.
                lock_catalogue_sources()
                results = import_csv_dir(
                    directory,
                    # A batch can repair an intermediate chain; validate the final state before committing.
                    partial(CurationEntry.objects.upsert, defer_location_alias_check=True),
                    upsert_edge_row,
                    lambda: [v.message for v in find_stored_violations()],
                )
        except (OSError, ValueError) as e:
            raise CommandError(str(e)) from e
        self.stdout.write(
            f"{results['created']} created, {results['updated']} updated, {results['unchanged']} unchanged"
        )
