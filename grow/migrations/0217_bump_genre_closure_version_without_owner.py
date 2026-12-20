"""Drop the owner column from the genre closure trigger on grow_criteria (#898).

0214/0215 pin ``user_id`` to NULL on the catalogue tables, so the column no longer changes. Leaving it in the
trigger's ``UPDATE OF`` list would make the later column drop depend on this trigger. The trigger keeps its other
columns and its events. Reinstalls the trigger of 0179 without ``user_id``; reversing restores it.
"""

from django.db import migrations

TRIGGER = "bump_genre_closure_version"
TABLE = "grow_criteria"
COLUMNS_WITH_OWNER = "uuid, name, tree_name, graph_node_id, user_id"
COLUMNS = "uuid, name, tree_name, graph_node_id"


def _replace(columns: str) -> list[str]:
    return [
        "SET LOCAL lock_timeout = '5s'",
        f"DROP TRIGGER {TRIGGER} ON {TABLE}",
        f"CREATE TRIGGER {TRIGGER} AFTER INSERT OR UPDATE OF {columns} OR DELETE OR TRUNCATE "
        f"ON {TABLE} FOR EACH STATEMENT EXECUTE FUNCTION {TRIGGER}()",
    ]


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0216_catalogue_owner_state"),
    ]
    operations = [
        migrations.RunSQL(_replace(COLUMNS), _replace(COLUMNS_WITH_OWNER)),
    ]
