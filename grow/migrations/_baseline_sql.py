"""Frozen SQL and rows of the baseline, for what Django's model state cannot express."""

import json
import uuid
from datetime import timedelta
from pathlib import Path

from django.utils import timezone

_DIRECTORY = Path(__file__).parent

SEARCH_NORM_SQL = """CREATE OR REPLACE FUNCTION public.grow_search_norm(text) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
    AS $$ SELECT pg_catalog.lower(public.unaccent('public.unaccent'::pg_catalog.regdictionary, $1)) $$"""


# pg_trgm declares these operators at the default cost of 1, so on a table as small as grow_criteria the planner prefers
# scanning every row (about 35 ms for a multi-word query) over the trigram index (about 1 ms).
# The ORM emits `%>`, whose function is the commutator.
TRIGRAM_COST_SQL = """ALTER FUNCTION public.word_similarity_op(text, text) COST 1000;
ALTER FUNCTION public.word_similarity_commutator_op(text, text) COST 1000"""


def install(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    # Django creates foreign keys and indexes when the migration ends, after this operation.
    for statement in schema_editor.deferred_sql:
        schema_editor.execute(statement)
    schema_editor.deferred_sql.clear()

    with schema_editor.connection.cursor() as cursor:
        cursor.execute(_read("_baseline_schema.sql"))
        _seed(cursor)
        # Pending deferred constraint checks forbid the trigger creation that follows.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(_read("_baseline_triggers.sql"))


def _read(name):
    return (_DIRECTORY / name).read_text(encoding="utf-8")


def _seed(cursor):
    now = timezone.now()
    cursor.execute(
        "INSERT INTO auth_user (id, password, is_superuser, username, first_name, last_name, email, is_staff, "
        "is_active, date_joined) VALUES (3, '', false, 'curation-bot', '', '', '', false, true, %s)",
        [now],
    )
    cursor.execute("SELECT setval(pg_get_serial_sequence('auth_user', 'id'), 3)")
    cursor.execute("INSERT INTO grow_user_profile (id, user_id, pseudo) VALUES (1, 3, 'curation-bot')")
    cursor.execute("SELECT setval(pg_get_serial_sequence('grow_user_profile', 'id'), 1)")

    cursor.execute("INSERT INTO the_music_tree_genre_kit_criteriatype (id, label) VALUES (0, 'genre'), (1, 'tag')")
    for type_id in (0, 1):
        playlist_id = uuid.uuid4()
        cursor.execute(
            "INSERT INTO the_music_tree_genre_kit_playlist (uuid, created_on, play_count) VALUES (%s, %s, 0)",
            [playlist_id, now],
        )
        cursor.execute(
            "INSERT INTO grow_criteria_playlist (playlist_id, type_id, views_count) VALUES (%s, %s, 0)",
            [playlist_id, type_id],
        )

    cursor.execute(
        "INSERT INTO grow_genre_tree_version (id, token, closure_token) VALUES (1, %s, %s)",
        [uuid.uuid4(), uuid.uuid4()],
    )
    cursor.execute(
        "INSERT INTO grow_reference_ownership (domain, owner) "
        "VALUES ('places', 'pipeline'), ('genres', 'pipeline'), ('tags', 'pipeline')"
    )
    cursor.execute("INSERT INTO grow_reference_state (id) VALUES (1)")
    _seed_curation(cursor, now)


def _seed_curation(cursor, now):
    rows = json.loads(_read("_baseline_rows.json"))
    # Creation dates keep the order of the rows.
    cursor.executemany(
        'INSERT INTO grow_curation_entry (uuid, created_on, list_name, key, "values", reason) '
        "VALUES (%s, %s, %s, %s, %s, %s)",
        [
            [
                uuid.uuid4(),
                now + timedelta(microseconds=position),
                row["list_name"],
                row["key"],
                json.dumps(row["values"]),
                row["reason"],
            ]
            for position, row in enumerate(rows["grow_curation_entry"])
        ],
    )
    rules = []
    for position, row in enumerate(rows["grow_genre_edge_rule"]):
        rule_id = uuid.uuid4()
        rules.append(
            [
                rule_id,
                now + timedelta(microseconds=position),
                row["action"],
                row["item_id"],
                row["reason"],
                row["relation"],
                row["target_item_id"],
                str(rule_id),
            ]
        )
    cursor.executemany(
        "INSERT INTO grow_genre_edge_rule "
        "(uuid, created_on, action, item_id, reason, relation, target_item_id, decision_id) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        rules,
    )
