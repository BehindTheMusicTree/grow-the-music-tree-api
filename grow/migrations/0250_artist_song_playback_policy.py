from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("grow", "0249_song_search_head_indexes")]

    operations = [
        migrations.AddField(
            model_name="artistsong",
            name="playback_policy",
            field=models.JSONField(null=True),
        ),
    ]
