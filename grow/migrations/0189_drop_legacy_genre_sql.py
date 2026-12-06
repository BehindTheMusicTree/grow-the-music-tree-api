"""Derive song membership from graph attributions and remove the cutover backup."""

from django.db import migrations, models

TRACK = "the_music_tree_genre_kit_track"
ATTRIBUTION = "the_music_tree_genre_kit_genregraphattribution"
NODE = "the_music_tree_genre_kit_genregraphnode"
DATASET = "the_music_tree_genre_kit_genregraphdataset"
SONG = "grow_song"
CRITERIA = "grow_criteria"
SKIP = "current_setting('grow.membership_maintenance', true) = 'on'"

LEGACY_TRIGGERS = (
    ("grow_song_genre_track_update", TRACK),
    ("grow_song_genre_dataset_insert", DATASET),
    ("grow_song_genre_dataset_delete", DATASET),
)
SQLITE_MEMBERSHIP_TRIGGERS = (
    "grow_song_genre_fill",
    "grow_song_genre_attribution_insert",
    "grow_song_genre_attribution_update",
    "grow_song_genre_attribution_delete",
    "grow_song_genre_node_update",
    "grow_song_genre_criteria_insert",
    "grow_song_genre_criteria_update",
    "grow_song_genre_criteria_delete",
)


def attributed_genre(track):
    return f"""SELECT c.uuid FROM {ATTRIBUTION} a
        JOIN {NODE} n ON n.id = a.node_id AND n.dataset_id = 'grow' AND n.is_active
        JOIN {CRITERIA} c ON c.graph_node_id = a.node_id WHERE a.track_id = {track} LIMIT 1"""


def legacy_genre(track):
    return f"""CASE WHEN EXISTS (SELECT 1 FROM {DATASET} WHERE key = 'grow')
        THEN ({attributed_genre(track)})
        ELSE (SELECT genre_id FROM {TRACK} WHERE uuid = {track}) END"""


def sqlite_statements(*, legacy):
    def effective_genre(track):
        if legacy:
            return legacy_genre(track)
        return f"({attributed_genre(track)})"

    def refresh(scope):
        return f"""UPDATE {SONG} SET genre_id = {effective_genre(f"{SONG}.track_id")}
            WHERE {scope} AND genre_id IS NOT {effective_genre(f"{SONG}.track_id")};"""

    def node_tracks(node_ids):
        return f"SELECT track_id FROM {ATTRIBUTION} WHERE node_id IN ({node_ids})"

    def trigger(name, event, table, scope, when=""):
        return f"CREATE TRIGGER {name} AFTER {event} ON {table}{when} BEGIN {refresh(scope)} END"

    yield trigger("grow_song_genre_fill", "INSERT", SONG, f"{SONG}.track_id = NEW.track_id")
    if legacy:
        yield trigger(
            "grow_song_genre_track_update",
            "UPDATE OF genre_id",
            TRACK,
            f"{SONG}.track_id = NEW.uuid",
            " WHEN OLD.genre_id IS NOT NEW.genre_id",
        )
    yield trigger("grow_song_genre_attribution_insert", "INSERT", ATTRIBUTION, f"{SONG}.track_id = NEW.track_id")
    yield trigger(
        "grow_song_genre_attribution_update",
        "UPDATE",
        ATTRIBUTION,
        f"{SONG}.track_id IN (NEW.track_id, OLD.track_id)",
    )
    yield trigger("grow_song_genre_attribution_delete", "DELETE", ATTRIBUTION, f"{SONG}.track_id = OLD.track_id")
    yield trigger(
        "grow_song_genre_node_update",
        "UPDATE OF is_active, dataset_id",
        NODE,
        f"{SONG}.track_id IN ({node_tracks('NEW.id')})",
    )
    yield trigger(
        "grow_song_genre_criteria_insert",
        "INSERT",
        CRITERIA,
        f"{SONG}.track_id IN ({node_tracks('NEW.graph_node_id')})",
    )
    yield trigger(
        "grow_song_genre_criteria_update",
        "UPDATE OF graph_node_id",
        CRITERIA,
        f"{SONG}.track_id IN ({node_tracks('NEW.graph_node_id, OLD.graph_node_id')})",
        " WHEN OLD.graph_node_id IS NOT NEW.graph_node_id",
    )
    yield trigger(
        "grow_song_genre_criteria_delete",
        "DELETE",
        CRITERIA,
        f"{SONG}.track_id IN ({node_tracks('OLD.graph_node_id')})",
    )
    if legacy:
        yield trigger("grow_song_genre_dataset_insert", "INSERT", DATASET, "1 = 1", " WHEN NEW.key = 'grow'")
        yield trigger("grow_song_genre_dataset_delete", "DELETE", DATASET, "1 = 1", " WHEN OLD.key = 'grow'")


def redefine_sqlite(schema_editor, *, legacy):
    """Swap the membership triggers in place. SQLite fires the AFTER triggers of an event newest first, and the
    catalogue counts (0141) rely on firing before `grow_song_genre_fill`: every trigger created after the first
    membership trigger is recreated in its original order, with the new membership triggers at that position."""
    membership = {*SQLITE_MEMBERSHIP_TRIGGERS, *(name for name, _ in LEGACY_TRIGGERS)}
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' ORDER BY rowid")
        triggers = cursor.fetchall()
    start = next(index for index, (name, _) in enumerate(triggers) if name in membership)
    later = [sql for name, sql in triggers[start:] if name not in membership]
    for name, _ in triggers[start:]:
        schema_editor.execute(f"DROP TRIGGER {name}")
    for statement in (*sqlite_statements(legacy=legacy), *later):
        schema_editor.execute(statement)


def remove_legacy_sql(apps, schema_editor):
    if schema_editor.connection.vendor == "sqlite":
        redefine_sqlite(schema_editor, legacy=False)
        return
    schema_editor.execute(f"""CREATE OR REPLACE FUNCTION grow_effective_genre(p_track uuid) RETURNS uuid AS $$
        {attributed_genre("p_track")} $$ LANGUAGE sql STABLE""")
    for name, table in LEGACY_TRIGGERS:
        schema_editor.execute(f"DROP TRIGGER {name} ON {table}")
    schema_editor.execute("DROP FUNCTION grow_song_genre_track_update()")
    schema_editor.execute("DROP FUNCTION grow_song_genre_dataset()")


def restore_legacy_sql(apps, schema_editor):
    if schema_editor.connection.vendor == "sqlite":
        redefine_sqlite(schema_editor, legacy=True)
        return
    schema_editor.execute(f"""CREATE OR REPLACE FUNCTION grow_effective_genre(p_track uuid) RETURNS uuid AS $$
        SELECT {legacy_genre("p_track")} $$ LANGUAGE sql STABLE""")
    schema_editor.execute(f"""CREATE FUNCTION grow_song_genre_track_update() RETURNS trigger AS $$
        BEGIN
            IF {SKIP} THEN RETURN NULL; END IF;
            UPDATE {SONG} s SET genre_id = grow_effective_genre(s.track_id)
            WHERE s.track_id IN (SELECT n.uuid FROM new_rows n JOIN old_rows o ON o.uuid = n.uuid
                WHERE o.genre_id IS DISTINCT FROM n.genre_id)
                AND s.genre_id IS DISTINCT FROM grow_effective_genre(s.track_id);
            RETURN NULL;
        END; $$ LANGUAGE plpgsql""")
    schema_editor.execute(f"""CREATE TRIGGER grow_song_genre_track_update AFTER UPDATE ON {TRACK}
        REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT
        EXECUTE FUNCTION grow_song_genre_track_update()""")
    schema_editor.execute(f"""CREATE FUNCTION grow_song_genre_dataset() RETURNS trigger AS $$
        BEGIN
            IF {SKIP} THEN RETURN NULL; END IF;
            IF EXISTS (SELECT 1 FROM changes WHERE key = 'grow') THEN
                UPDATE {SONG} s SET genre_id = grow_effective_genre(s.track_id)
                WHERE s.genre_id IS DISTINCT FROM grow_effective_genre(s.track_id);
            END IF;
            RETURN NULL;
        END; $$ LANGUAGE plpgsql""")
    for event, ref in (("INSERT", "NEW"), ("DELETE", "OLD")):
        schema_editor.execute(f"""CREATE TRIGGER grow_song_genre_dataset_{event.lower()} AFTER {event} ON {DATASET}
            REFERENCING {ref} TABLE AS changes FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_dataset()""")


REVIEW_METADATA = (
    (
        ~models.Q(kind="songs")
        & models.Q(graph_revision__isnull=True, membership_revision__isnull=True, expected_parts__isnull=True)
    )
    | models.Q(
        kind="songs", graph_revision__isnull=False, membership_revision__isnull=False, expected_parts__isnull=False
    )
    | models.Q(
        kind="artists", graph_revision__isnull=True, membership_revision__isnull=True, expected_parts__isnull=False
    )
)


def check_catalogue(apps, schema_editor):
    using = schema_editor.connection.alias
    runs = apps.get_model("grow", "BulkImportRun").objects.using(using)
    if runs.exclude(REVIEW_METADATA).exists():
        raise RuntimeError("Import runs without the required review metadata must be cleared before migration")
    datasets = apps.get_model("the_music_tree_genre_kit", "GenreGraphDataset").objects.using(using)
    songs = apps.get_model("grow", "Song").objects.using(using)
    if not datasets.filter(pk="grow").exists() and songs.exists():
        raise RuntimeError("Cannot migrate a song catalogue without a reference graph")


class Migration(migrations.Migration):
    dependencies = [("grow", "0188_remove_cultural_role_lists")]
    operations = [
        migrations.RunPython(check_catalogue, migrations.RunPython.noop),
        migrations.RunPython(remove_legacy_sql, restore_legacy_sql),
        migrations.DeleteModel(name="GenreGraphAssignmentBackup"),
        migrations.RemoveField(model_name="genregraphimport", name="has_initial_assignment_backup"),
        migrations.RemoveConstraint(model_name="bulkimportrun", name="grow_import_review_metadata_complete"),
        migrations.AddConstraint(
            model_name="bulkimportrun",
            constraint=models.CheckConstraint(condition=REVIEW_METADATA, name="grow_import_review_metadata_complete"),
        ),
    ]
