import time

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

# Only the names scripts/deploy-migrate.py gives its phases: this command never terminates another client.
APP_PREFIX = "grow-deploy-migrate-"


class Command(BaseCommand):
    help = "Terminate the Postgres backends of one deploy phase. Exits 1 if some are still running at the timeout."

    def add_arguments(self, parser):
        parser.add_argument("--application-name", required=True, help="application_name of the phase to stop")
        parser.add_argument("--timeout", type=int, required=True, help="Seconds to wait before failing")
        parser.add_argument("--interval", type=float, default=1.0, help="Seconds between checks")

    def handle(self, *args, application_name, timeout, interval, **options):
        if not application_name.startswith(APP_PREFIX):
            raise CommandError(f"refusing to terminate backends of '{application_name}': not a deploy-migrate name")
        deadline = time.monotonic() + timeout
        while True:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pid, pg_terminate_backend(pid, 5000) FROM pg_stat_activity "
                    "WHERE application_name = %s AND pid <> pg_backend_pid()",
                    [application_name],
                )
                pids = [pid for pid, _ in cursor.fetchall()]
            if not pids:
                self.stdout.write(f"No backend of {application_name} left.")
                return
            if time.monotonic() >= deadline:
                raise CommandError(f"backends of {application_name} still running after {timeout}s: {pids}")
            self.stdout.write(f"Terminating backends of {application_name}: {pids}")
            time.sleep(min(interval, max(0, deadline - time.monotonic())))
