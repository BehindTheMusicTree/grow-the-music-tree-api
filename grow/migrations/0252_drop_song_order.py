from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0251_retire_song_order_writers"),
    ]

    operations = [
        migrations.DeleteModel(name="SongOrderState"),
        migrations.DeleteModel(name="SongOrder"),
    ]
