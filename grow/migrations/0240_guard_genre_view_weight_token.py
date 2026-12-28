"""Rotate the genre tree token only when a write changed a `grow_genre_view_weight` row (#1055).

`grow_song` triggers upsert view deltas even when there are none, and a statement trigger fires for empty statements
too. TRUNCATE has no transition table, so it always rotates.
"""

from django.db import migrations

WEIGHT = "grow_genre_view_weight"
TRANSITIONS = {"insert": "NEW", "update": "NEW", "delete": "OLD"}

FORWARDS = [
    f"DROP TRIGGER bump_genre_tree_version ON {WEIGHT}",
    """CREATE FUNCTION bump_genre_tree_version_for_weights() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF EXISTS (SELECT 1 FROM affected_weights) THEN
            UPDATE grow_genre_tree_version SET token = gen_random_uuid() WHERE id = 1;
        END IF;
        RETURN NULL;
    END $$""",
    *[
        f"""CREATE TRIGGER bump_genre_tree_version_{event} AFTER {event.upper()} ON {WEIGHT}
            REFERENCING {transition} TABLE AS affected_weights
            FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version_for_weights()"""
        for event, transition in TRANSITIONS.items()
    ],
    f"""CREATE TRIGGER bump_genre_tree_version_truncate AFTER TRUNCATE ON {WEIGHT}
        FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version()""",
]

BACKWARDS = [
    *[f"DROP TRIGGER bump_genre_tree_version_{event} ON {WEIGHT}" for event in (*TRANSITIONS, "truncate")],
    "DROP FUNCTION bump_genre_tree_version_for_weights()",
    f"""CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON {WEIGHT}
        FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version()""",
]


class Migration(migrations.Migration):
    dependencies = [("grow", "0239_retire_playlists")]

    operations = [migrations.RunSQL(sql=FORWARDS, reverse_sql=BACKWARDS)]
