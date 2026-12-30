from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0250_artist_search_name_index"),
    ]

    operations = [
        migrations.DeleteModel(name="SongOrderState"),
        migrations.DeleteModel(name="SongOrder"),
    ]
