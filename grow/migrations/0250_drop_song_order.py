from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0249_song_search_head_indexes"),
    ]

    operations = [
        migrations.DeleteModel(name="SongOrderState"),
        migrations.DeleteModel(name="SongOrder"),
    ]
