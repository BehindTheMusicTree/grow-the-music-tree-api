from django.db import migrations


class Migration(migrations.Migration):
    """Drops the foreign key to the kit's ImportRun before that table is deleted (kit 0033)."""

    dependencies = [
        ("grow", "0210_review_item_overview_name_ambiguous"),
    ]

    run_before = [
        ("the_music_tree_genre_kit", "0033_delete_importrun"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="genre",
            name="last_seen_run",
        ),
    ]
