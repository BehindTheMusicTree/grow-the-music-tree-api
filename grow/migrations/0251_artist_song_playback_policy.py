from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("grow", "0250_artist_search_name_index")]

    operations = [
        migrations.AddField(
            model_name="artistsong",
            name="playback_policy",
            field=models.JSONField(null=True),
        ),
    ]
