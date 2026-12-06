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


def attributed_genre(track):
    return f"""SELECT c.uuid FROM {ATTRIBUTION} a
        JOIN {NODE} n ON n.id = a.node_id AND n.dataset_id = 'grow' AND n.is_active
        JOIN {CRITERIA} c ON c.graph_node_id = a.node_id WHERE a.track_id = {track} LIMIT 1"""


def legacy_genre(track):
    return f"""CASE WHEN EXISTS (SELECT 1 FROM {DATASET} WHERE key = 'grow')
        THEN ({attributed_genre(track)})
        ELSE (SELECT genre_id FROM {TRACK} WHERE uuid = {track}) END"""


def remove_legacy_sql(apps, schema_editor):
    schema_editor.execute(f"""CREATE OR REPLACE FUNCTION grow_effective_genre(p_track uuid) RETURNS uuid AS $$
        {attributed_genre("p_track")} $$ LANGUAGE sql STABLE""")
    for name, table in LEGACY_TRIGGERS:
        schema_editor.execute(f"DROP TRIGGER {name} ON {table}")
    schema_editor.execute("DROP FUNCTION grow_song_genre_track_update()")
    schema_editor.execute("DROP FUNCTION grow_song_genre_dataset()")


def restore_legacy_sql(apps, schema_editor):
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
