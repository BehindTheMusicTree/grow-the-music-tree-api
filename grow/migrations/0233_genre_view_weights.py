"""Views per genre, independent of playlist storage (#805).

Statement triggers on `grow_song` keep the direct weight of each genre; readers roll them up over the extended-scope
closures (`grow/genre_music/views.py`), so a reparented genre moves its views without any song write.
"""

from django.db import migrations, models

SONG = "grow_song"
WEIGHT = "grow_genre_view_weight"
PLAYABLE = "genre_id IS NOT NULL AND youtube_video_id IS NOT NULL AND youtube_unplayable_reason IS NULL"


def _contributions(rows: str, sign: str) -> str:
    return (
        f"SELECT genre_id, {sign}coalesce(youtube_view_count, 0)::bigint AS n FROM {rows} WHERE {PLAYABLE}"
    )


def _apply(sources: str) -> str:
    return f"""INSERT INTO {WEIGHT} AS w (genre_id, views_count)
        SELECT genre_id, sum(n)::bigint FROM ({sources}) c GROUP BY genre_id HAVING sum(n) <> 0 ORDER BY genre_id
        ON CONFLICT (genre_id) DO UPDATE SET views_count = w.views_count + excluded.views_count"""


def _trigger(event: str, references: str, sources: str) -> str:
    name = f"genre_view_weight_{event.lower()}"
    return f"""
        CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            {_apply(sources)};
            RETURN NULL;
        END $$;
        CREATE TRIGGER {name} AFTER {event} ON {SONG}
            REFERENCING {references} FOR EACH STATEMENT EXECUTE FUNCTION {name}();
    """


FORWARDS = [
    _trigger("INSERT", "NEW TABLE AS new_rows", _contributions("new_rows", "")),
    _trigger("DELETE", "OLD TABLE AS old_rows", _contributions("old_rows", "-")),
    _trigger(
        "UPDATE",
        "OLD TABLE AS old_rows NEW TABLE AS new_rows",
        f"{_contributions('new_rows', '')} UNION ALL {_contributions('old_rows', '-')}",
    ),
    f"""
        CREATE FUNCTION genre_view_weight_truncate() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            DELETE FROM {WEIGHT};
            RETURN NULL;
        END $$;
        CREATE TRIGGER genre_view_weight_truncate AFTER TRUNCATE ON {SONG}
            FOR EACH STATEMENT EXECUTE FUNCTION genre_view_weight_truncate();
    """,
    # The triggers above lock grow_song against writes until commit, so the backfill cannot miss one.
    _apply(_contributions(SONG, "")),
    f"""CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON {WEIGHT}
        FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version()""",
    """CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON grow_genre_closure
        FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version()""",
]

BACKWARDS = [
    "DROP TRIGGER bump_genre_tree_version ON grow_genre_closure",
    *[
        f"DROP TRIGGER genre_view_weight_{event} ON {SONG}; DROP FUNCTION genre_view_weight_{event}()"
        for event in ("insert", "delete", "update", "truncate")
    ],
]


class Migration(migrations.Migration):
    dependencies = [("grow", "0232_song_search_title_rank_index")]

    operations = [
        migrations.CreateModel(
            name="GenreViewWeight",
            fields=[
                ("genre_id", models.UUIDField(primary_key=True, serialize=False)),
                ("views_count", models.BigIntegerField()),
            ],
            options={"db_table": "grow_genre_view_weight"},
        ),
        migrations.RunSQL(FORWARDS, BACKWARDS),
    ]
