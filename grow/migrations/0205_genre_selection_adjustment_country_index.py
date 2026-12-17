import django.contrib.postgres.operations
from django.db import migrations, models


class Migration(migrations.Migration):
    # CREATE INDEX CONCURRENTLY cannot run inside a transaction.
    atomic = False

    dependencies = [
        ("grow", "0204_genre_selection_counts"),
    ]

    operations = [
        django.contrib.postgres.operations.AddIndexConcurrently(
            model_name="genreselectionadjustment",
            index=models.Index(fields=["country"], name="genre_adj_country_lookup"),
        ),
    ]
