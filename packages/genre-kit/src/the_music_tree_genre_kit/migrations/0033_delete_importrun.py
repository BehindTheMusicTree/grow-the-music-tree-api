from django.db import migrations


class Migration(migrations.Migration):
    """Drops the kit's ImportRun table. The grow and fixture-app ``last_seen_run`` foreign keys to it are removed
    by migrations that run before this one (``run_before`` on each), so the table has no referrer left.
    """

    dependencies = [
        ("the_music_tree_genre_kit", "0032_graph_contract_8"),
    ]

    operations = [
        migrations.DeleteModel(
            name="ImportRun",
        ),
    ]
