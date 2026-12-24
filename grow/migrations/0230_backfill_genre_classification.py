import json

from django.db import migrations

WORLD_ROOT_ID = "Q205049"
EDGE_TYPES = {"classification", "succession"}

# Frozen copy of the statement publication runs (`closure_projection.CLASSIFICATION_SQL`).
CLASSIFICATION_SQL = """
    WITH RECURSIVE reach (descendant, ancestor) AS (
        SELECT c.uuid, c.uuid FROM grow_criteria c
        JOIN the_music_tree_genre_kit_genregraphnode n ON n.id = c.graph_node_id AND n.is_active
        WHERE n.dataset_id = 'grow'
        UNION
        SELECT r.descendant, p.parent_id FROM reach r
        JOIN grow_genre_classification_parent p ON p.child_id = r.ancestor
    )
    INSERT INTO grow_genre_closure (playlist_id, ancestor_id, scope, descendant_id)
    SELECT cp.playlist_id, r.ancestor, 'classification', r.descendant
    FROM reach r JOIN grow_criteria_playlist cp ON cp.criteria_id = r.ancestor
"""


def backfill(apps, schema_editor):
    """Project the published graph's typed parents, roots and classification closures, as publication does from now
    on. Idempotent: it replaces what it projects."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT r.payload FROM the_music_tree_genre_kit_genregraphrevision r "
            "JOIN the_music_tree_genre_kit_genregraphdataset d ON r.revision = d.revision WHERE d.key = 'grow'"
        )
        row = cursor.fetchone()
    if row is None:
        return
    payload = json.loads(row[0]) if isinstance(row[0], str) else row[0]
    Criteria = apps.get_model("grow", "Criteria")
    Parent = apps.get_model("grow", "GenreClassificationParent")
    Root = apps.get_model("grow", "GenreClassificationRoot")
    identities = dict(Criteria.objects.filter(genre_graph_id__isnull=False).values_list("genre_graph_id", "pk"))
    edges = {
        (identities[relation["childId"]], identities[relation["parentId"]]): relation["type"]
        for relation in payload["relations"]
        if relation["type"] in EDGE_TYPES and relation["childId"] in identities and relation["parentId"] in identities
    }
    Parent.objects.all().delete()
    Parent.objects.bulk_create(
        Parent(child_id=child, parent_id=parent, type=edge_type)
        for (child, parent), edge_type in sorted(edges.items(), key=str)
    )
    declared = {root["nodeId"] for root in payload["globalRoots"]} | {WORLD_ROOT_ID}
    Root.objects.all().delete()
    Root.objects.bulk_create(
        Root(genre_id=identities[identity]) for identity in sorted(declared) if identity in identities
    )
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("DELETE FROM grow_genre_closure WHERE scope = 'classification'")
        cursor.execute(CLASSIFICATION_SQL)


class Migration(migrations.Migration):
    dependencies = [("grow", "0229_genre_classification_edge_types")]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
