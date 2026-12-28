from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("fixture_app", "0030_track_genre")]
    run_before = [("the_music_tree_genre_kit", "0035_remove_track_playlists_and_more")]

    operations = [
        migrations.DeleteModel(name="CriteriaPlaylist"),
        migrations.DeleteModel(name="ManualPlaylist"),
    ]
