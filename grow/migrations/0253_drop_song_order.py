from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0252_artist_song_playback_policy"),
    ]

    operations = [
        migrations.DeleteModel(name="SongOrderState"),
        migrations.DeleteModel(name="SongOrder"),
    ]
