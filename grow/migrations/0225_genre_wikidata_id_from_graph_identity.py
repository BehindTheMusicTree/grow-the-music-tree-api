from django.db import migrations
from the_music_tree_api_kit.field.AppCharField import AppCharField

# An unchanged graph or a replay returns before publishing, so bound rows are filled here.
# Reverse is a no-op: the column is only read, and the older code reads a filled value correctly.
FILL_WIKIDATA_ID = """
UPDATE grow_genre AS genre
SET wikidata_id = criteria.semantic_identity
FROM grow_criteria AS criteria
WHERE criteria.uuid = genre.criteria_ptr_id
    AND criteria.semantic_identity IS NOT NULL
    AND genre.wikidata_id IS DISTINCT FROM criteria.semantic_identity
"""


class Migration(migrations.Migration):
    dependencies = [("grow", "0224_review_item_root_reasons")]

    operations = [
        migrations.AlterField(
            model_name="genre",
            name="wikidata_id",
            field=AppCharField(
                blank=True, db_column="wikidata_id", max_length=255, null=True
            ),
        ),
        migrations.RunSQL(FILL_WIKIDATA_ID, migrations.RunSQL.noop),
    ]
