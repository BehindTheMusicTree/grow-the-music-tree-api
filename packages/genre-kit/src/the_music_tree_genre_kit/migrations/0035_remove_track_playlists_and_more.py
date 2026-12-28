"""Delete the playlist models (#805). Apps with models inheriting from `Playlist` delete them first (`run_before`)."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("the_music_tree_genre_kit", "0034_remove_track_genre")]

    operations = [
        migrations.RemoveField(model_name="track", name="playlists"),
        migrations.DeleteModel(name="TrackPlaylistRel"),
        migrations.DeleteModel(name="Playlist"),
    ]
