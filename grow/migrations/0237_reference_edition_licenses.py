from django.db import migrations, models


class Migration(migrations.Migration):
    """The tables are empty, so the default only lets the columns be added."""

    dependencies = [("grow", "0002_baseline_catalogue")]

    operations = [
        migrations.AddField(
            model_name=model_name,
            name="licenses",
            field=models.JSONField(default=list),
            preserve_default=False,
        )
        for model_name in ("regionedition", "genreedition")
    ]
