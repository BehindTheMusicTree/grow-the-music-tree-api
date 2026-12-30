from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("grow", "0251_retire_song_order_writers")]

    operations = [
        migrations.AddField(
            model_name="artistsong",
            name="playback_policy",
            field=models.JSONField(null=True),
        ),
    ]
