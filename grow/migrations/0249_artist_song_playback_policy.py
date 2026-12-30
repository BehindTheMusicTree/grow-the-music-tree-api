from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("grow", "0248_alter_curationreviewitem_reason")]

    operations = [
        migrations.AddField(
            model_name="artistsong",
            name="playback_policy",
            field=models.JSONField(null=True),
        ),
    ]
