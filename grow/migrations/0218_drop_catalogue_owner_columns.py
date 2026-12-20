"""Drop the physical catalogue owner columns (#898 contraction, after PR 2 is deployed).

Migration 0216 removed the owner from the Django state, and 0214/0215 pinned `user_id` to NULL on the catalogue tables.
This migration removes the columns themselves. The kit tables keep theirs: they belong to the genre kit, which still
owns its own `user` field.

The forward direction refuses to run if an import run or attempt still carries a non-NULL `user_id`: that column
records a former owner, while the import actor now lives in `actor_id`. Catalogue tables need no such guard, since
the CHECK constraints of 0214 hold their owner at NULL.

The reverse direction restores the columns as NULL, with the foreign keys, CHECK constraints, indexes and predicates
they had at 0217. The owner values are gone after a forward run, which is why the guard above exists.

The reverse appends the restored columns at the end of each table, not at their former position. Schema checks that
compare column order, such as the catalogue benchmark's `export_perf_catalogue --plan`, report drift on a database
rolled back to 0217 until the table is rebuilt.
"""

from django.db import migrations

CATALOGUE_OWNED = {
    "grow_album": ("grow_album_user_id_8367c9d0_fk_auth_user_id", "grow_album_user_id_8367c9d0"),
    "grow_artist": ("grow_artist_user_id_4cb4ec4f_fk_auth_user_id", "grow_artist_user_id_4cb4ec4f"),
    "grow_criteria": ("grow_criteria_user_id_6db6ec01_fk_auth_user_id", "grow_criteria_user_id_6db6ec01"),
    "grow_curation_entry": (
        "grow_curation_entry_user_id_56a37d53_fk_auth_user_id",
        "grow_curation_entry_user_id_56a37d53",
    ),
    "grow_genre_edge_rule": (
        "grow_genre_edge_rule_user_id_a0ab662e_fk_auth_user_id",
        "grow_genre_edge_rule_user_id_a0ab662e",
    ),
    "grow_history_entry": (
        "grow_history_entry_user_id_32db5354_fk_auth_user_id",
        "grow_history_entry_user_id_32db5354",
    ),
    "grow_play": ("grow_play_user_id_5e806d73_fk_auth_user_id", "grow_play_user_id_5e806d73"),
}
# Attempt before run: import finalization (grow/bulk_import/status.py reconcile) locks the attempt row, then updates the
# run; the reverse order lets the LOCK TABLE below deadlock with it (#908).
IMPORT_TABLES = ("grow_import_attempt", "grow_bulk_import_run")


def _guard_sql(table: str) -> str:
    return f"""
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM {table} WHERE user_id IS NOT NULL) THEN
        RAISE EXCEPTION '{table}.user_id holds a former owner; stop and decide before dropping it';
    END IF;
END $$;
"""


def _reverse_table_sql(table: str, fk: str, index: str) -> list[str]:
    check = f"{table}_no_catalogue_owner"
    return [
        f"ALTER TABLE {table} ADD COLUMN user_id integer NULL",
        f"ALTER TABLE {table} ADD CONSTRAINT {check} CHECK (user_id IS NULL) NOT VALID",
        f"ALTER TABLE {table} VALIDATE CONSTRAINT {check}",
        f"ALTER TABLE {table} ADD CONSTRAINT {fk} FOREIGN KEY (user_id) REFERENCES auth_user(id)"
        " DEFERRABLE INITIALLY DEFERRED NOT VALID",
        f"ALTER TABLE {table} VALIDATE CONSTRAINT {fk}",
        f"CREATE INDEX {index} ON {table} (user_id)",
    ]


FORWARD = [
    "SET LOCAL lock_timeout = '5s'",
    # Locked before the guards: a concurrent writer must not commit a former owner between the check and the DROP.
    f"LOCK TABLE {', '.join(IMPORT_TABLES)} IN ACCESS EXCLUSIVE MODE",
    *(_guard_sql(table) for table in IMPORT_TABLES),
    # Constraints whose predicate or expression cites user_id: dropped explicitly, then rebuilt without it below.
    "ALTER TABLE grow_criteria DROP CONSTRAINT graph_criteria_reference_genre",
    "DROP INDEX unique_canonical_name",
    # DROP COLUMN takes each table's CHECK, foreign key and owner indexes with it.
    *(f"ALTER TABLE {table} DROP COLUMN user_id RESTRICT" for table in (*CATALOGUE_OWNED, *IMPORT_TABLES)),
    "CREATE UNIQUE INDEX unique_canonical_name ON grow_criteria (lower((name)::text))"
    " WHERE (graph_node_id IS NULL AND semantic_identity IS NULL)",
    "ALTER TABLE grow_criteria ADD CONSTRAINT graph_criteria_reference_genre"
    " CHECK (graph_node_id IS NULL OR type_id = 0)",
]

REVERSE = [
    "SET LOCAL lock_timeout = '5s'",
    "DROP INDEX unique_canonical_name",
    "ALTER TABLE grow_criteria DROP CONSTRAINT graph_criteria_reference_genre",
    *(
        statement
        for table, (fk, index) in CATALOGUE_OWNED.items()
        for statement in _reverse_table_sql(table, fk, index)
    ),
    *(f"ALTER TABLE {table} ADD COLUMN user_id integer NULL" for table in IMPORT_TABLES),
    "CREATE INDEX criteria_user_name_idx ON grow_criteria (user_id, name)",
    "CREATE INDEX criteria_user_uuid_idx ON grow_criteria (user_id, uuid)",
    "CREATE UNIQUE INDEX unique_name_per_user ON grow_criteria (lower((name)::text), user_id)"
    " WHERE (user_id IS NOT NULL)",
    "CREATE UNIQUE INDEX unique_canonical_name ON grow_criteria (lower((name)::text))"
    " WHERE (graph_node_id IS NULL AND semantic_identity IS NULL AND user_id IS NULL)",
    "ALTER TABLE grow_criteria ADD CONSTRAINT graph_criteria_reference_genre"
    " CHECK (graph_node_id IS NULL OR (type_id = 0 AND user_id IS NULL)) NOT VALID",
    "ALTER TABLE grow_criteria VALIDATE CONSTRAINT graph_criteria_reference_genre",
    "CREATE INDEX grow_play_user_id_bc89eb_idx ON grow_play (user_id, content_type_id, object_pk)",
]


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0217_bump_genre_closure_version_without_owner"),
    ]

    operations = [
        migrations.RunSQL(sql=FORWARD, reverse_sql=REVERSE),
    ]
