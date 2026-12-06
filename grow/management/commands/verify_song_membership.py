from django.core.management.base import BaseCommand, CommandError
from the_music_tree_genre_graph import GraphValidationError

from grow.genre_music.catalogue_verification import song_membership_drift_summary


class Command(BaseCommand):
    help = "Verify, in one set-based query, that every song's membership genre matches its derived genre."

    def add_arguments(self, parser):
        parser.add_argument("--database", default="default")
        parser.add_argument("--sample", type=int, default=20)

    def handle(self, *args, **options):
        if options["sample"] < 0:
            raise CommandError("--sample must be zero or positive")
        try:
            count, sample = song_membership_drift_summary(using=options["database"], sample=options["sample"])
        except GraphValidationError as error:
            raise CommandError(str(error)) from error
        if count:
            raise CommandError(f"{count} songs with a drifted membership genre, e.g. {', '.join(map(str, sample))}")
        self.stdout.write(self.style.SUCCESS("Verified song membership genres"))
