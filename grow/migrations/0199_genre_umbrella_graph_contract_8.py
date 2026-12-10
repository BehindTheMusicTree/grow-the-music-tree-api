"""Resync `Genre.is_umbrella` with the graph node flag the kit's contract 8 migration (0032) rewrote.

The graph import writes `Genre.is_umbrella` only when it publishes a revision, and no revision is published in the
deployment window, so the stored copies would keep the contract 7 flags.
"""

from django.db import migrations


def resync_umbrellas(apps, schema_editor):
    # Literal flags: an update cannot compare with a joined field.
    Genre = apps.get_model("grow", "Genre")
    for flag in (True, False):
        Genre.objects.filter(graph_node__isnull=False, graph_node__is_umbrella=flag).exclude(is_umbrella=flag).update(
            is_umbrella=flag
        )


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0198_null_genre_playlist_positions"),
        ("the_music_tree_genre_kit", "0032_graph_contract_8"),
    ]

    operations = [
        migrations.RunPython(resync_umbrellas, migrations.RunPython.noop),
    ]
