from django.db import migrations


class Migration(migrations.Migration):
    """Genres are placed by the published graph only: drop the display tree the import used to project on their rows.

    `type_id = 0` is `CriteriaTypePks.GENRE`; tags keep their tree.
    """

    dependencies = [("grow", "0241_drop_genre_not_in_graph_reason")]

    operations = [
        migrations.RunSQL(
            """UPDATE grow_criteria SET parent_id = NULL, root_id = uuid
            WHERE type_id = 0 AND (parent_id IS NOT NULL OR root_id IS DISTINCT FROM uuid)""",
            migrations.RunSQL.noop,
        )
    ]
