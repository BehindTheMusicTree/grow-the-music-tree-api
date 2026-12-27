import django.db.models.deletion
import django.utils.timezone
import the_music_tree_api_kit.field
import the_music_tree_api_kit.field.foreign_key.AppForeignKey
import the_music_tree_api_kit.field.foreign_key.PrivateForeignKey
import the_music_tree_api_kit.field.foreign_key.PrivateManyToManyField
import uuid
from django.conf import settings
from django.db import migrations, models
from django.contrib.postgres.operations import TrigramExtension, UnaccentExtension

from grow.migrations._baseline_sql import SEARCH_NORM_SQL, TRIGRAM_COST_SQL


class Migration(migrations.Migration):
    initial = True

    replaces = [
        ("grow", "0001_initial"),
        ("grow", "0002_seed_criteria_types"),
        ("grow", "0003_create_system_user"),
    ]

    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("the_music_tree_genre_kit", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        TrigramExtension(),
        migrations.RunSQL(TRIGRAM_COST_SQL, migrations.RunSQL.noop),
        UnaccentExtension(),
        migrations.RunSQL(SEARCH_NORM_SQL, migrations.RunSQL.noop),
        migrations.CreateModel(
            name='Criteria',
            fields=[
                ('uuid', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False, unique=True)),
                ('created_on', models.DateTimeField(default=django.utils.timezone.now, editable=False)),
                ('updated_on', models.DateTimeField(null=True)),
                ('_name', the_music_tree_api_kit.field.AppCharField(db_column='name', max_length=256)),
                ('parent', the_music_tree_api_kit.field.foreign_key.PrivateForeignKey.PrivateForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='children', to='grow.criteria')),
                ('root', the_music_tree_api_kit.field.foreign_key.PrivateForeignKey.PrivateForeignKey(on_delete=django.db.models.deletion.DO_NOTHING, related_name='descendants', to='grow.criteria')),
                ('type', the_music_tree_api_kit.field.foreign_key.AppForeignKey.AppForeignKey(on_delete=django.db.models.deletion.CASCADE, to='the_music_tree_genre_kit.criteriatype')),
                ('summary', models.TextField(blank=True, db_column='summary', null=True)),
                ('tree_name', models.CharField(choices=[('global', 'Global'), ('regional', 'Regional')], default='global', max_length=16)),
                ('folded_name', models.GeneratedField(db_persist=True, expression=models.Func(models.F('_name'), function='grow_search_norm'), output_field=models.TextField())),
            ],
            options={
                'verbose_name': 'Criteria',
                'verbose_name_plural': 'Criterias',
                'db_table': 'grow_criteria',
            },
        ),
        migrations.CreateModel(
            name='Artist',
            fields=[
                ('uuid', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False, unique=True)),
                ('created_on', models.DateTimeField(default=django.utils.timezone.now, editable=False)),
                ('updated_on', models.DateTimeField(null=True)),
                ('_name', the_music_tree_api_kit.field.AppCharField(db_column='name', default=None, max_length=2048)),
                ('begin_year', models.SmallIntegerField(blank=True, null=True)),
                ('country', models.CharField(blank=True, max_length=2, null=True)),
                ('end_year', models.SmallIntegerField(blank=True, null=True)),
                ('ended', models.BooleanField(default=False)),
                ('musicbrainz_artist_id', models.UUIDField(blank=True, null=True, unique=True)),
                ('type', models.TextField(blank=True, choices=[('person', 'Person'), ('group', 'Group'), ('orchestra', 'Orchestra'), ('choir', 'Choir'), ('character', 'Character'), ('other', 'Other')], null=True)),
                ('disambiguation', models.TextField(blank=True, null=True)),
                ('recording_count', models.PositiveIntegerField(db_default=0)),
                ('folded_name', models.GeneratedField(db_persist=True, expression=models.Func(models.F('_name'), function='grow_search_norm'), output_field=models.TextField())),
                ('image_author', models.TextField(blank=True, null=True)),
                ('image_license', models.TextField(blank=True, null=True)),
                ('image_license_url', models.URLField(blank=True, max_length=2048, null=True)),
                ('image_page_url', models.URLField(blank=True, max_length=2048, null=True)),
                ('image_url', models.URLField(blank=True, max_length=2048, null=True)),
                ('origin_kind', models.TextField(blank=True, null=True)),
                ('origin_latitude', models.FloatField(blank=True, null=True)),
                ('origin_longitude', models.FloatField(blank=True, null=True)),
                ('origin_name', models.TextField(blank=True, null=True)),
                ('origin_region_id', models.CharField(blank=True, max_length=64, null=True)),
                ('origin_source', models.TextField(blank=True, choices=[('begin_area', 'Begin Area'), ('area', 'Area')], null=True)),
                ('origin_wikidata_id', models.CharField(blank=True, max_length=32, null=True)),
            ],
            options={
                'db_table': 'grow_artist',
                'constraints': [models.CheckConstraint(condition=models.Q(('_name', ''), _negated=True), name='artist_non_empty_name'), models.CheckConstraint(condition=models.Q(models.Q(('image_license__isnull', False), ('image_page_url__isnull', False), ('image_url__isnull', False)), models.Q(('image_author__isnull', True), ('image_license__isnull', True), ('image_license_url__isnull', True), ('image_page_url__isnull', True), ('image_url__isnull', True)), _connector='OR'), name='artist_image_complete'), models.CheckConstraint(condition=models.Q(models.Q(('origin_name__isnull', False), ('origin_source__isnull', False)), models.Q(('origin_kind__isnull', True), ('origin_latitude__isnull', True), ('origin_longitude__isnull', True), ('origin_name__isnull', True), ('origin_region_id__isnull', True), ('origin_source__isnull', True), ('origin_wikidata_id__isnull', True)), _connector='OR'), name='artist_origin_complete')],
            },
        ),
        migrations.CreateModel(
            name='Album',
            fields=[
                ('uuid', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False, unique=True)),
                ('created_on', models.DateTimeField(default=django.utils.timezone.now, editable=False)),
                ('updated_on', models.DateTimeField(null=True)),
                ('_name', the_music_tree_api_kit.field.AppCharField(db_column='name', default=None, max_length=2048)),
                ('year', the_music_tree_api_kit.field.AppCharField(default=None, max_length=4, null=True)),
                ('musicbrainz_release_group_id', models.UUIDField(blank=True, null=True, unique=True)),
                ('primary_type', models.TextField(blank=True, null=True)),
                ('secondary_types', models.JSONField(blank=True, default=list)),
                ('album_artists', the_music_tree_api_kit.field.foreign_key.PrivateManyToManyField.PrivateManyToManyField(related_name='albums', to='grow.artist')),
            ],
            options={
                'db_table': 'grow_album',
                'constraints': [models.CheckConstraint(condition=models.Q(('_name', ''), _negated=True), name='album_non_empty_name')],
            },
        ),
        migrations.AddConstraint(
            model_name='criteria',
            constraint=models.CheckConstraint(condition=models.Q(('_name', ''), _negated=True), name='criteria_non_empty_name'),
        ),
    ]
