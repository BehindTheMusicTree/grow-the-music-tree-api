import re

from django.apps import apps

TABLE = re.compile(r"grow_[a-z0-9]+(?:_[a-z0-9]+)*")
# Shipped under Django's default name; renaming them needs a table-rename migration.
DEFAULT_NAMED = {"grow_genregraphimport", "grow_genregraphassignmentbackup"}


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def test_grow_tables_are_snake_case():
    """Raw SQL (merges, triggers, the catalogue harness) names these tables: a multi-word model sets `db_table`."""
    offenders = set()
    for model in apps.get_app_config("grow").get_models(include_auto_created=True):
        table = model._meta.db_table
        concatenated = table == f"grow_{model._meta.model_name}" and _snake(model.__name__) != model._meta.model_name
        if not TABLE.fullmatch(table) or concatenated:
            offenders.add(table)
    assert offenders == DEFAULT_NAMED
