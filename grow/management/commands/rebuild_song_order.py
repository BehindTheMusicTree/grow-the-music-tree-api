from django.core.management.base import BaseCommand, CommandError

from grow.song_order.rebuild import check_song_order, rebuild_song_order


class Command(BaseCommand):
    help = "Build the exact song order projection, or check an existing build for drift."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--check", action="store_true", help="Check readiness and drift without writing.")

    def handle(self, *args, check: bool = False, **options) -> None:
        try:
            if not check:
                self.stdout.write(f"song order rebuilt: {rebuild_song_order()} songs")
                return
            drift = check_song_order()
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        result = ", ".join(f"{name}={count}" for name, count in drift.items())
        if any(drift.values()):
            raise CommandError(f"Song order projection drift: {result}")
        self.stdout.write(result)
