import json

import django.db.models.deletion
from django.db import migrations, models

DATASET = "the_music_tree_genre_kit_genregraphdataset"


def backfill(apps, schema_editor):
    """Project the regions of the published graph, as publication does from now on.

    No stored graph has locations yet, so there is nothing to backfill for them."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT r.payload FROM the_music_tree_genre_kit_genregraphrevision r "
            f"JOIN {DATASET} d ON r.revision = d.revision WHERE d.key = 'grow'"
        )
        row = cursor.fetchone()
    if row is None:
        return
    payload = json.loads(row[0]) if isinstance(row[0], str) else row[0]
    if payload["contractVersion"] != 9:
        return
    from the_music_tree_genre_graph import GenreGraph

    graph = GenreGraph(payload)
    Criteria = apps.get_model("grow", "Criteria")
    Region = apps.get_model("grow", "GenreRegion")
    identities = dict(Criteria.objects.filter(genre_graph_id__isnull=False).values_list("genre_graph_id", "pk"))
    rows = []
    for identity in sorted(identities.keys() & graph.node_ids):
        if graph.node(identity)["isOverview"]:
            continue
        own = graph.parents(identity, "membership")
        rows.extend(
            Region(genre_id=identities[identity], region_id=identities[region], is_inherited=region not in own)
            for region in sorted(graph.regions(identity))
        )
    Region.objects.bulk_create(rows)


class Migration(migrations.Migration):

    dependencies = [
        ("grow", "0226_genre_wikidata_id_from_graph_identity"),
    ]

    operations = [
        migrations.CreateModel(
            name="GenreLocation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[("origin", "origin"), ("anchor", "anchor")], max_length=16)),
                ("place_id", models.CharField(max_length=255)),
                ("sources", models.JSONField()),
                (
                    "genre",
                    models.ForeignKey(
                        db_index=False,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="locations",
                        to="grow.criteria",
                    ),
                ),
            ],
            options={
                "db_table": "grow_genre_location",
                "constraints": [
                    models.UniqueConstraint(fields=("genre", "kind", "place_id"), name="genre_location_unique")
                ],
            },
        ),
        migrations.CreateModel(
            name="GenreRegion",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("is_inherited", models.BooleanField()),
                (
                    "genre",
                    models.ForeignKey(
                        db_index=False,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="region_links",
                        to="grow.criteria",
                    ),
                ),
                (
                    "region",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="+", to="grow.criteria"
                    ),
                ),
            ],
            options={
                "db_table": "grow_genre_region",
                "constraints": [models.UniqueConstraint(fields=("genre", "region"), name="genre_region_unique")],
            },
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
