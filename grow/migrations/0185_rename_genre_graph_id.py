from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("grow", "0184_import_attempt_sql_samples")]

    operations = [
        # Existing workers and the graph binding trigger still use the same physical column.
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveConstraint(model_name="criteria", name="unique_canonical_name"),
                migrations.RenameField(model_name="criteria", old_name="semantic_identity", new_name="genre_graph_id"),
                migrations.AlterField(
                    model_name="criteria",
                    name="genre_graph_id",
                    field=models.CharField(
                        blank=True, db_column="semantic_identity", max_length=255, null=True, unique=True
                    ),
                ),
                migrations.AddConstraint(
                    model_name="criteria",
                    constraint=models.UniqueConstraint(
                        models.functions.Lower("_name"),
                        condition=models.Q(user__isnull=True, graph_node__isnull=True, genre_graph_id__isnull=True),
                        name="unique_canonical_name",
                    ),
                ),
            ],
        ),
    ]
