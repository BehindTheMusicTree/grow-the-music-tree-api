from importlib import import_module

from django.core.management.base import CommandError
from django.core.management.commands.migrate import Command as MigrateCommand
from django.db import connections
from django.db.migrations.recorder import MigrationRecorder

_BASELINE_MODULES = ("grow.migrations.0001_baseline_core", "grow.migrations.0002_baseline_catalogue")
INCOMPLETE_HISTORY_ERROR = (
    "Incomplete Grow migration history; migrate with the pre-baseline version first "
    "(recreate the database instead if its first installation was interrupted)."
)


class Command(MigrateCommand):
    def handle(self, *args, **options):
        _reject_incomplete_history(options["database"])
        return super().handle(*args, **options)


def _reject_incomplete_history(database):
    # Django drops a partly applied replacement, and the migrations it replaces are gone: the check must come first.
    replaced = {tuple(key) for name in _BASELINE_MODULES for key in import_module(name).Migration.replaces}
    applied = replaced & set(MigrationRecorder(connections[database]).applied_migrations())
    if applied and applied != replaced:
        raise CommandError(INCOMPLETE_HISTORY_ERROR)
