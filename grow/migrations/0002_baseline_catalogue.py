import django.contrib.postgres.search
import django.core.validators
import django.db.models.deletion
import django.db.models.functions.comparison
import django.db.models.functions.text
import django.utils.timezone
import grow.model.curation.GenreEdgeRule
import the_music_tree_api_kit.field
import the_music_tree_api_kit.field.foreign_key.AppForeignKey
import the_music_tree_api_kit.field.foreign_key.PrivateManyToManyField
import the_music_tree_api_kit.field.foreign_key.PrivateOneToOneField
import uuid
from django.conf import settings
from django.db import migrations, models

from grow.migrations._baseline_sql import install


class Migration(migrations.Migration):
    replaces = [
        ("grow", "0004_track_trackplaylistrel_and_more"),
        ("grow", "0005_backfill_criterialess_playlists"),
        ("grow", "0006_move_track_to_genre_kit"),
        ("grow", "0007_delete_grow_track"),
        ("grow", "0008_move_playlist_to_genre_kit"),
        ("grow", "0008_rename_legacy_playlist_index"),
        ("grow", "0009_delete_grow_playlist"),
        ("grow", "0010_move_track_playlist_rel_to_genre_kit"),
        ("grow", "0011_delete_grow_track_playlist_rel"),
        ("grow", "0012_criteria_side"),
        ("grow", "0013_create_prototype_user"),
        ("grow", "0014_alter_youtubetrack_youtube_video_id"),
        ("grow", "0015_alter_criteria_side"),
        ("grow", "0016_genre_mti"),
        ("grow", "0017_criteria_summary"),
        ("grow", "0018_genre_essential_tracks"),
        ("grow", "0019_delete_prototype_user"),
        ("grow", "0020_genre_wikidata_id"),
        ("grow", "0021_genre_is_excluded_genre_is_manually_edited"),
        ("grow", "0022_youtubetrack_is_manually_edited_historyentry"),
        ("grow", "0023_nullable_user"),
        ("grow", "0024_ownerless_reference_data"),
        ("grow", "0025_criteria_multi_parents_and_genre_source"),
        ("grow", "0026_backfill_genre_source"),
        ("grow", "0027_case_insensitive_name_and_wikidata_id_constraints"),
        ("grow", "0028_genre_has_name_conflict"),
        ("grow", "0029_history_action_name_conflict_resolved"),
        ("grow", "0030_genre_is_unaccepted_root"),
        ("grow", "0031_userprofile"),
        ("grow", "0032_historyentry_actor"),
        ("grow", "0033_criteria_tree_name"),
        ("grow", "0034_curation_entry"),
        ("grow", "0035_seed_curation_entries"),
        ("grow", "0036_locked_genres_to_curation_entries"),
        ("grow", "0037_curation_history_list_name"),
        ("grow", "0038_curation_sync_state"),
        ("grow", "0039_genre_tree_version"),
        ("grow", "0040_youtube_track_unplayable_reason"),
        ("grow", "0041_import_run"),
        ("grow", "0042_genre_precedence_curation_list"),
        ("grow", "0043_youtube_track_musicbrainz_recording_id"),
        ("grow", "0044_bulk_song_import"),
        ("grow", "0045_alter_artist__name"),
        ("grow", "0046_curation_apply_request"),
        ("grow", "0047_pipeline_run_request"),
        ("grow", "0048_remove_criteriaplaylist_parent_and_more"),
        ("grow", "0049_pipeline_run_request_origin"),
        ("grow", "0050_rename_youtube_track_to_recording"),
        ("grow", "0051_drop_unplayable_playlist_rels"),
        ("grow", "0052_artist_page_data"),
        ("grow", "0053_recording_first_release_year"),
        ("grow", "0054_album_name_length"),
        ("grow", "0055_artist_link_unique"),
        ("grow", "0056_pipeline_run_sync_kind_artists_stages"),
        ("grow", "0057_curation_review_item"),
        ("grow", "0058_admin_curation_lists"),
        ("grow", "0059_curation_review_item_choices"),
        ("grow", "0060_bulk_import_delta_mode"),
        ("grow", "0061_curation_review_item_evidence"),
        ("grow", "0062_bulk_import_run_requeue"),
        ("grow", "0063_genre_description_summary_source_url"),
        ("grow", "0064_genre_is_umbrella_curation_lists"),
        ("grow", "0065_curation_list_renames_and_precedence_qids"),
        ("grow", "0066_bulk_table_autovacuum"),
        ("grow", "0067_wikidata_item"),
        ("grow", "0068_curation_drop_derived_labels"),
        ("grow", "0069_artist_search_data"),
        ("grow", "0070_artist_search_indexes"),
        ("grow", "0071_geohistory_curation_lists"),
        ("grow", "0072_rename_recording_to_song"),
        ("grow", "0073_entity_additions_curation_list"),
        ("grow", "0074_artist_recording_count_all_songs"),
        ("grow", "0075_artist_search_name_norm"),
        ("grow", "0076_tradition_curation_lists"),
        ("grow", "0077_genealogy_snapshot"),
        ("grow", "0078_youtube_view_count"),
        ("grow", "0079_genre_disambiguation_curation_lists"),
        ("grow", "0080_genre_scene_curation_list"),
        ("grow", "0081_artist_image"),
        ("grow", "0082_core_electronic_scene_split"),
        ("grow", "0083_genre_disambiguation_trap_rb"),
        ("grow", "0084_alter_genre_summary_source_url"),
        ("grow", "0085_criteria_playlist_views_count"),
        ("grow", "0086_region_map"),
        ("grow", "0087_pop_side_item_ids"),
        ("grow", "0088_core_electronic_strays"),
        ("grow", "0089_region_overrides_curation_list"),
        ("grow", "0090_region_map_tileset_index"),
        ("grow", "0091_views_count_song_update_skip"),
        ("grow", "0092_song_import_staging_genre_wikidata_id"),
        ("grow", "0093_playlist_direct_songs_count"),
        ("grow", "0094_backfill_direct_songs_count"),
        ("grow", "0095_history_entry_content_index"),
        ("grow", "0096_import_run_step_timings"),
        ("grow", "0097_three_parent_axes_curation_lists"),
        ("grow", "0098_song_recording_count"),
        ("grow", "0099_song_search"),
        ("grow", "0100_forced_canonical_genres_list"),
        ("grow", "0101_qualify_search_norm"),
        ("grow", "0102_curation_umbrella_list_renames"),
        ("grow", "0103_import_attempt"),
        ("grow", "0104_song_youtube_region_restriction_and_more"),
        ("grow", "0105_alter_curationentry_list_name_and_more"),
        ("grow", "0106_criteria_folded_name"),
        ("grow", "0106_track_genre_tree_version"),
        ("grow", "0107_genre_membership_counts"),
        ("grow", "0108_maintain_genre_membership_counts"),
        ("grow", "0109_merge_20261107_0321"),
        ("grow", "0110_federated_state_overrides_list"),
        ("grow", "0111_cultural_roles"),
        ("grow", "0112_genre_edge_rules"),
        ("grow", "0113_review_item_invalid_rule_reasons"),
        ("grow", "0114_genre_catalogue_counts"),
        ("grow", "0115_maintain_genre_catalogue_counts"),
        ("grow", "0116_region_map_snapshot_hidden_regions_checksum"),
        ("grow", "0117_song_restricted_policy_index"),
        ("grow", "0118_maintain_track_playlist_rel_genre"),
        ("grow", "0119_genre_trees_import"),
        ("grow", "0120_genre_commons_image"),
        ("grow", "0121_artist_origin"),
        ("grow", "0122_artist_origin_kind_nullable"),
        ("grow", "0123_curation_bot_profile"),
        ("grow", "0124_genre_essential_song_position"),
        ("grow", "0125_synthetic_overview_review_reasons"),
        ("grow", "0126_musicbrainz_free_genre_tags_list"),
        ("grow", "0127_tradition_extra_places_list"),
        ("grow", "0128_pipeline_run_discogs_gold_region_map_stages"),
        ("grow", "0129_semantic_genre_graph"),
        ("grow", "0130_graph_import_archive"),
        ("grow", "0131_graph_identity_retirement"),
        ("grow", "0132_permanent_graph_bindings"),
        ("grow", "0133_graph_node_tree_version"),
        ("grow", "0134_initial_assignment_backup_receipt"),
        ("grow", "0135_songassignmentstaging"),
        ("grow", "0136_import_part_manifests"),
        ("grow", "0137_import_review_metadata_constraint"),
        ("grow", "0138_remove_legacy_direct_songs_count"),
        ("grow", "0139_overview_status_overrides_list"),
        ("grow", "0140_song_membership_boundary"),
        ("grow", "0141_semantic_catalogue_projection"),
        ("grow", "0142_semantic_playlist_projection"),
        ("grow", "0143_song_genre_triggers_null_flag"),
        ("grow", "0144_drop_single_assignment_guard"),
        ("grow", "0145_song_genre_undo"),
        ("grow", "0146_artist_song"),
        ("grow", "0147_regional_graph_decision_lists"),
        ("grow", "0148_regional_overview_types_data"),
        ("grow", "0149_projection_fingerprint"),
        ("grow", "0150_genre_merges_list"),
        ("grow", "0151_canonical_roots_list"),
        ("grow", "0152_song_genre_provenance"),
        ("grow", "0153_genre_derivations_list"),
        ("grow", "0154_adopt_admin_genres_as_local_nodes"),
        ("grow", "0155_retire_expression_styles"),
        ("grow", "0156_cultural_place_overrides"),
        ("grow", "0157_pipeline_step_telemetry"),
        ("grow", "0158_async_genre_graph_import"),
        ("grow", "0159_gate_graph_evidence_links"),
        ("grow", "0160_alter_pipelinerunrequest_stage"),
        ("grow", "0161_import_attempt_worker_absent_since"),
        ("grow", "0162_genre_alias_targets"),
        ("grow", "0163_alter_pipelinerunrequest_stage_importing_graph"),
        ("grow", "0164_import_pipeline_run_link"),
        ("grow", "0165_drop_alias_legacy_unmigrated"),
        ("grow", "0166_genre_alias_target_ids"),
        ("grow", "0167_review_item_genre_not_in_graph"),
        ("grow", "0168_criteria_tree_name_global"),
        ("grow", "0169_genre_edge_relations"),
        ("grow", "0170_curation_list_global_names"),
        ("grow", "0171_global_names_choices"),
        ("grow", "0172_pipelinerunrequest_artists_snapshot_sha256_and_more"),
        ("grow", "0173_remove_bulkimportrun_grow_import_review_metadata_complete_and_more"),
        ("grow", "0174_entity_lineage_overrides_list"),
        ("grow", "0175_genre_additions"),
        ("grow", "0176_genre_additions_choices"),
        ("grow", "0177_graph_dataset_tree_version"),
        ("grow", "0178_genre_classification_parent"),
        ("grow", "0179_genre_closure_token"),
        ("grow", "0180_genre_closure"),
        ("grow", "0181_snake_case_graph_tables"),
        ("grow", "0182_entity_additions_country_kind"),
        ("grow", "0183_song_genre_unchanged_gate"),
        ("grow", "0184_import_attempt_sql_samples"),
        ("grow", "0185_rename_genre_graph_id"),
        ("grow", "0186_partition_import_staging"),
        ("grow", "0187_worker_job"),
        ("grow", "0188_remove_cultural_role_lists"),
        ("grow", "0189_remove_entity_membership_overrides"),
        ("grow", "0190_drop_genre_trees_import"),
        ("grow", "0191_song_genre_trigger_empty_scope"),
        ("grow", "0192_genre_graph_import_run"),
        ("grow", "0193_drop_criteria_lineage"),
        ("grow", "0194_entity_succession_removals_historical_periods_lists"),
        ("grow", "0195_entity_period_splits_list"),
        ("grow", "0196_retire_place_relation_overrides"),
        ("grow", "0197_criteria_tmt_id"),
        ("grow", "0198_null_genre_playlist_positions"),
        ("grow", "0199_drop_legacy_song_genre"),
        ("grow", "0200_genre_umbrella_graph_contract_8"),
        ("grow", "0201_location_aliases"),
        ("grow", "0202_iso_3166_qids_list"),
        ("grow", "0203_genre_retirement_wave_approvals_list"),
        ("grow", "0204_genre_selection_counts"),
        ("grow", "0205_genre_selection_adjustment_country_index"),
        ("grow", "0206_artist_selection_counts"),
        ("grow", "0207_drop_region_map_hidden_regions_checksum"),
        ("grow", "0208_region_parent_overrides_curation_list"),
        ("grow", "0209_genre_merge_operation"),
        ("grow", "0210_review_item_overview_name_ambiguous"),
        ("grow", "0211_remove_genre_last_seen_run"),
        ("grow", "0212_track_gate_without_genre"),
        ("grow", "0213_import_actor_expand"),
        ("grow", "0214_catalogue_owner_check"),
        ("grow", "0215_validate_catalogue_owner_check"),
        ("grow", "0216_catalogue_owner_state"),
        ("grow", "0217_bump_genre_closure_version_without_owner"),
        ("grow", "0218_drop_catalogue_owner_columns"),
        ("grow", "0219_clear_retired_silver_telemetry"),
        ("grow", "0220_place_anchor_choices"),
        ("grow", "0221_place_anchorings_from_regional"),
        ("grow", "0222_repair_place_anchoring_decisions"),
        ("grow", "0223_region_parent_overrides_action"),
        ("grow", "0224_review_item_root_reasons"),
        ("grow", "0225_genre_origins_list"),
        ("grow", "0226_genre_wikidata_id_from_graph_identity"),
        ("grow", "0227_genre_locations"),
        ("grow", "0228_region_map_place"),
        ("grow", "0229_genre_classification_edge_types"),
        ("grow", "0230_backfill_genre_classification"),
        ("grow", "0231_song_playable_genre_index"),
        ("grow", "0232_song_search_title_rank_index"),
        ("grow", "0233_curation_entity_kind_subdivision"),
        ("grow", "0234_song_search_top_band_indexes"),
        ("grow", "0235_reference_editions"),
        ("grow", "0236_source_differences"),
    ]

    dependencies = [
        # The seeded user has no `last_login`, which is mandatory in the first `auth` migrations.
        ('auth', '0012_alter_user_first_name_max_length'),
        ("grow", "0001_baseline_core"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("the_music_tree_genre_kit", "0034_remove_track_genre"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='criteria',
            name='graph_node',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='grow_criteria', to='the_music_tree_genre_kit.genregraphnode'),
        ),
        migrations.AddField(
            model_name='criteria',
            name='genre_graph_id',
            field=models.CharField(blank=True, db_column='semantic_identity', max_length=255, null=True, unique=True),
        ),
        migrations.AddField(
            model_name='criteria',
            name='tmt_id',
            field=models.CharField(max_length=16, null=True, unique=True),
        ),
        migrations.AddConstraint(
            model_name='criteria',
            constraint=models.UniqueConstraint(django.db.models.functions.text.Lower('_name'), condition=models.Q(('genre_graph_id__isnull', True), ('graph_node__isnull', True)), name='unique_canonical_name'),
        ),
        migrations.AddConstraint(
            model_name='criteria',
            constraint=models.CheckConstraint(condition=models.Q(('graph_node__isnull', True), ('type_id', 0), _connector='OR'), name='graph_criteria_reference_genre'),
        ),
        migrations.CreateModel(
            name='ArtistSelectionState',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('ready', models.BooleanField(default=False)),
                ('rebuilt_on', models.DateTimeField()),
                ('fingerprint', models.CharField(max_length=64)),
            ],
            options={
                'db_table': 'grow_artist_selection_state',
            },
        ),
        migrations.CreateModel(
            name='ArtistSongState',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('ready', models.BooleanField(default=False)),
                ('rebuilt_on', models.DateTimeField(null=True)),
                ('fingerprint', models.CharField(max_length=64, null=True)),
            ],
            options={
                'db_table': 'grow_artist_song_state',
            },
        ),
        migrations.CreateModel(
            name='BulkImportRun',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_on', models.DateTimeField(auto_now_add=True)),
                ('committed_on', models.DateTimeField(null=True)),
                ('kind', models.TextField(choices=[('global_tree', 'Global Tree'), ('regional_tree', 'Regional Tree'), ('genre_graph', 'Genre Graph'), ('songs', 'Songs'), ('artists', 'Artists'), ('unresolved_genre_tags', 'Unresolved Genre Tags'), ('genealogy', 'Genealogy'), ('region_map', 'Region Map')])),
                ('mode', models.TextField(choices=[('full', 'Full'), ('delta', 'Delta')], default='full')),
                ('record', models.BooleanField(default=False)),
                ('started_on', models.DateTimeField(null=True)),
                ('expected_parts', models.JSONField(null=True)),
                ('graph_revision', models.UUIDField(null=True)),
                ('membership_revision', models.UUIDField(null=True)),
            ],
            options={
                'db_table': 'grow_bulk_import_run',
            },
        ),
        migrations.CreateModel(
            name='CurationExport',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('exported_on', models.DateTimeField(unique=True)),
                ('snapshot', models.JSONField(null=True)),
                ('genre_alias_revisions', models.JSONField(null=True)),
            ],
            options={
                'db_table': 'grow_curation_export',
            },
        ),
        migrations.CreateModel(
            name='CurationSyncState',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('applied_export_on', models.DateTimeField(null=True)),
                ('genre_alias_publication', models.JSONField(null=True)),
            ],
            options={
                'db_table': 'grow_curation_sync_state',
            },
        ),
        migrations.CreateModel(
            name='GenreGraphImport',
            fields=[
                ('revision', models.UUIDField(primary_key=True, serialize=False)),
                ('mapping', models.JSONField()),
                ('curation_exported_on', models.DateTimeField()),
                ('created_on', models.DateTimeField(auto_now_add=True)),
                ('retirements', models.JSONField(default=dict)),
            ],
            options={
                'db_table': 'grow_genre_graph_import',
            },
        ),
        migrations.CreateModel(
            name='GenreGraphImportPayload',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('run_id', models.BigIntegerField(unique=True)),
                ('payload', models.JSONField()),
            ],
            options={
                'db_table': 'grow_genre_graph_import_payload',
            },
        ),
        migrations.CreateModel(
            name='GenreSelectionState',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('ready', models.BooleanField(default=False)),
                ('rebuilt_on', models.DateTimeField()),
                ('fingerprint', models.CharField(max_length=64)),
            ],
            options={
                'db_table': 'grow_genre_selection_state',
            },
        ),
        migrations.CreateModel(
            name='GenreTreeVersion',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('token', models.UUIDField()),
                ('closure_token', models.UUIDField()),
            ],
            options={
                'db_table': 'grow_genre_tree_version',
            },
        ),
        migrations.CreateModel(
            name='ImportReceipt',
            fields=[
                ('run_id', models.BigIntegerField(primary_key=True, serialize=False)),
                ('applied_at', models.DateTimeField(auto_now_add=True)),
                ('result', models.JSONField()),
            ],
            options={
                'db_table': 'grow_import_receipt',
            },
        ),
        migrations.CreateModel(
            name='ReferenceContent',
            fields=[
                ('sha256', models.CharField(max_length=64, primary_key=True, serialize=False)),
                ('body', models.BinaryField()),
                ('size', models.PositiveBigIntegerField()),
            ],
            options={
                'db_table': 'grow_reference_content',
            },
        ),
        migrations.CreateModel(
            name='RegionMapFile',
            fields=[
                ('sha256', models.CharField(max_length=64, primary_key=True, serialize=False)),
                ('body', models.BinaryField()),
                ('size', models.PositiveIntegerField()),
            ],
            options={
                'db_table': 'grow_region_map_file',
            },
        ),
        migrations.CreateModel(
            name='RegionMapPlace',
            fields=[
                ('identifier', models.TextField(primary_key=True, serialize=False)),
                ('place_id', models.TextField()),
            ],
            options={
                'db_table': 'grow_region_map_place',
            },
        ),
        migrations.CreateModel(
            name='Song',
            fields=[
                ('track', the_music_tree_api_kit.field.foreign_key.PrivateOneToOneField.PrivateOneToOneField(on_delete=django.db.models.deletion.CASCADE, parent_link=True, primary_key=True, related_name='song', serialize=False, to='the_music_tree_genre_kit.track')),
                ('youtube_video_id', the_music_tree_api_kit.field.AppCharField(blank=True, max_length=11, null=True)),
                ('is_manually_edited', models.BooleanField(default=False)),
                ('youtube_unplayable_reason', models.CharField(blank=True, choices=[('not_found', 'Not Found'), ('not_embeddable', 'Not Embeddable'), ('private', 'Private'), ('not_processed', 'Not Processed'), ('region_whitelisted', 'Region Whitelisted')], max_length=32, null=True)),
                ('musicbrainz_recording_id', models.UUIDField(blank=True, null=True, unique=True)),
                ('first_release_year', models.PositiveSmallIntegerField(blank=True, null=True)),
                ('youtube_view_count', models.PositiveBigIntegerField(blank=True, null=True)),
                ('recording_count', models.PositiveIntegerField(blank=True, null=True)),
                ('youtube_region_restriction', models.JSONField(blank=True, null=True)),
            ],
            options={
                'verbose_name': 'Song',
                'verbose_name_plural': 'Songs',
                'db_table': 'grow_song',
            },
            bases=('the_music_tree_genre_kit.track',),
        ),
        migrations.CreateModel(
            name='SongSearchState',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('ready', models.BooleanField(default=False)),
                ('rebuilt_on', models.DateTimeField(null=True)),
                ('fingerprint', models.CharField(max_length=64, null=True)),
            ],
            options={
                'db_table': 'grow_song_search_state',
            },
        ),
        migrations.CreateModel(
            name='SourceDifferenceReport',
            fields=[
                ('object_type', models.CharField(max_length=64, primary_key=True, serialize=False)),
                ('reported_on', models.DateTimeField()),
                ('count', models.PositiveIntegerField()),
            ],
            options={
                'db_table': 'grow_source_difference_report',
            },
        ),
        migrations.CreateModel(
            name='WikidataItem',
            fields=[
                ('item_id', models.CharField(max_length=64, primary_key=True, serialize=False)),
                ('label', models.TextField()),
            ],
            options={
                'db_table': 'grow_wikidata_item',
            },
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
            migrations.CreateModel(
                name='ArtistImportStaging',
                fields=[
                    ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                    ('run_id', models.BigIntegerField()),
                    ('part', models.PositiveIntegerField()),
                    ('musicbrainz_artist_id', models.UUIDField()),
                    ('data', models.JSONField()),
                ],
                options={
                    'db_table': 'grow_artist_import_staging',
                    'indexes': [models.Index(fields=['run_id', 'part'], name='grow_artist_staging_run_idx')],
                },
            ),
            ]
        ),
        migrations.CreateModel(
            name='ArtistMembership',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('begin_year', models.SmallIntegerField(blank=True, null=True)),
                ('end_year', models.SmallIntegerField(blank=True, null=True)),
                ('ended', models.BooleanField(default=False)),
                ('roles', models.JSONField(blank=True, default=list)),
                ('group', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='members', to='grow.artist')),
                ('member', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='member_of', to='grow.artist')),
            ],
            options={
                'db_table': 'grow_artist_membership',
            },
        ),
        migrations.CreateModel(
            name='ArtistSelectionCount',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('artist_id', models.UUIDField()),
                ('node_id', models.BigIntegerField(null=True)),
                ('catalogue', models.PositiveBigIntegerField()),
                ('attemptable', models.PositiveBigIntegerField()),
                ('restricted', models.JSONField(default=dict)),
            ],
            options={
                'db_table': 'grow_artist_selection_count',
                'constraints': [models.UniqueConstraint(fields=('artist_id', 'node_id'), name='artist_selection_bucket', nulls_distinct=False), models.CheckConstraint(condition=models.Q(('attemptable__lte', models.F('catalogue'))), name='artist_selection_playable_range')],
            },
        ),
        migrations.CreateModel(
            name='ArtistSelectionPolicy',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('policy', models.JSONField()),
            ],
            options={
                'db_table': 'grow_artist_selection_policy',
                'constraints': [models.UniqueConstraint(fields=('policy',), name='artist_selection_policy_value')],
            },
        ),
        migrations.CreateModel(
            name='BulkImportDeletion',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('run_id', models.BigIntegerField()),
                ('part', models.PositiveIntegerField()),
                ('musicbrainz_id', models.UUIDField()),
            ],
            options={
                'db_table': 'grow_bulk_import_deletion',
                'indexes': [models.Index(fields=['run_id'], name='grow_bulk_deletion_run_idx')],
            },
        ),
        migrations.CreateModel(
            name='Changeset',
            fields=[
                ('uuid', models.UUIDField(default=uuid.uuid7, editable=False, primary_key=True, serialize=False)),
                ('reason', models.TextField()),
                ('status', models.CharField(choices=[('draft', 'Draft'), ('published', 'Published'), ('abandoned', 'Abandoned')], default='draft', max_length=16)),
                ('origin', models.CharField(choices=[('manual', 'Manual'), ('proposal', 'Proposal'), ('import', 'Import'), ('revert', 'Revert')], max_length=16)),
                ('created_on', models.DateTimeField(auto_now_add=True)),
                ('author', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('published_by', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('reverts', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='grow.changeset')),
            ],
            options={
                'db_table': 'grow_reference_changeset',
            },
        ),
        migrations.CreateModel(
            name='Genre',
            fields=[
                ('criteria_ptr', the_music_tree_api_kit.field.foreign_key.PrivateOneToOneField.PrivateOneToOneField(on_delete=django.db.models.deletion.CASCADE, parent_link=True, primary_key=True, related_name='genre', serialize=False, to='grow.criteria')),
                ('side', the_music_tree_api_kit.field.AppCharField(blank=True, choices=[('core', 'Core'), ('pop', 'Pop')], db_column='side', max_length=4, null=True)),
                ('wikidata_id', the_music_tree_api_kit.field.AppCharField(blank=True, db_column='wikidata_id', max_length=255, null=True)),
                ('is_excluded', models.BooleanField(default=False)),
                ('is_manually_edited', models.BooleanField(default=False)),
                ('source', the_music_tree_api_kit.field.AppCharField(choices=[('pipeline', 'Pipeline'), ('app', 'App'), ('admin', 'Admin')], default='app', max_length=8)),
                ('has_name_conflict', models.BooleanField(default=False)),
                ('is_unaccepted_root', models.BooleanField(default=False)),
                ('description', models.TextField(blank=True, db_column='description', null=True)),
                ('summary_source_url', models.URLField(blank=True, db_column='summary_source_url', max_length=500, null=True, validators=[django.core.validators.URLValidator(schemes=['http', 'https'])])),
                ('is_umbrella', models.BooleanField(default=False)),
                ('scene', the_music_tree_api_kit.field.AppCharField(blank=True, choices=[('commercial', 'Commercial'), ('underground', 'Underground')], db_column='scene', max_length=16, null=True)),
                ('image_author', models.TextField(blank=True, null=True)),
                ('image_license', models.TextField(blank=True, null=True)),
                ('image_license_url', models.URLField(blank=True, max_length=2048, null=True)),
                ('image_page_url', models.URLField(blank=True, max_length=2048, null=True)),
                ('image_url', models.URLField(blank=True, max_length=2048, null=True)),
            ],
            options={
                'db_table': 'grow_genre',
            },
            bases=('grow.criteria', models.Model),
        ),
        migrations.CreateModel(
            name='GenreClassificationRoot',
            fields=[
                ('genre', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True, related_name='+', serialize=False, to='grow.criteria')),
            ],
            options={
                'db_table': 'grow_genre_classification_root',
            },
        ),
        migrations.CreateModel(
            name='Tag',
            fields=[
            ],
            options={
                'db_table': 'grow_tag',
                'proxy': True,
                'indexes': [],
                'constraints': [],
            },
            bases=('grow.criteria',),
        ),
        migrations.CreateModel(
            name='CriteriaPlaylist',
            fields=[
                ('playlist', the_music_tree_api_kit.field.foreign_key.PrivateOneToOneField.PrivateOneToOneField(on_delete=django.db.models.deletion.CASCADE, parent_link=True, primary_key=True, related_name='criteria_playlist', serialize=False, to='the_music_tree_genre_kit.playlist')),
                ('criteria', the_music_tree_api_kit.field.foreign_key.PrivateOneToOneField.PrivateOneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='criteria_playlist', to='grow.criteria')),
                ('type', the_music_tree_api_kit.field.foreign_key.AppForeignKey.AppForeignKey(on_delete=django.db.models.deletion.CASCADE, to='the_music_tree_genre_kit.criteriatype')),
                ('views_count', models.PositiveBigIntegerField(db_default=0, default=0)),
            ],
            options={
                'verbose_name': 'Criteria Playlist',
                'verbose_name_plural': 'Criteria Playlists',
                'db_table': 'grow_criteria_playlist',
            },
            bases=('the_music_tree_genre_kit.playlist', models.Model),
        ),
        migrations.CreateModel(
            name='GenrePlaylist',
            fields=[
            ],
            options={
                'db_table': 'grow_genre_playlist',
                'proxy': True,
                'indexes': [],
                'constraints': [],
            },
            bases=('grow.criteriaplaylist',),
        ),
        migrations.CreateModel(
            name='TagPlaylist',
            fields=[
            ],
            options={
                'db_table': 'grow_tag_playlist',
                'proxy': True,
                'indexes': [],
                'constraints': [],
            },
            bases=('grow.criteriaplaylist',),
        ),
        migrations.CreateModel(
            name='CurationEntry',
            fields=[
                ('uuid', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False, unique=True)),
                ('created_on', models.DateTimeField(default=django.utils.timezone.now, editable=False)),
                ('updated_on', models.DateTimeField(null=True)),
                ('list_name', models.CharField(choices=[('genre_additions', 'genre_additions'), ('capitalized_words', 'capitalized_words'), ('duplicate_genres', 'duplicate_genres'), ('indigenous_to_exclusions', 'indigenous_to_exclusions'), ('label_overrides', 'label_overrides'), ('forced_global_genres', 'forced_global_genres'), ('out_of_scope_genres', 'out_of_scope_genres'), ('overview_reclassifications', 'overview_reclassifications'), ('global_roots', 'global_roots'), ('regional_anchorings', 'regional_anchorings'), ('place_anchorings', 'place_anchorings'), ('genre_merges', 'genre_merges'), ('regional_overview_types', 'regional_overview_types'), ('synthetic_overview_resolutions', 'synthetic_overview_resolutions'), ('technique_genres', 'technique_genres'), ('theme_genres', 'theme_genres'), ('umbrella_non_stylistic_genres', 'umbrella_non_stylistic_genres'), ('umbrella_stylistic_genres', 'umbrella_stylistic_genres'), ('global_genre_scene', 'global_genre_scene'), ('accepted_non_genre_tags', 'accepted_non_genre_tags'), ('musicbrainz_free_genre_tags', 'musicbrainz_free_genre_tags'), ('global_genre_pop_side', 'global_genre_pop_side'), ('genre_alias', 'genre_alias'), ('genre_disambiguation', 'genre_disambiguation'), ('genre_disambiguation_context', 'genre_disambiguation_context'), ('song_genre', 'song_genre'), ('recording_youtube_video', 'recording_youtube_video'), ('essential_songs', 'essential_songs'), ('summary_overrides', 'summary_overrides'), ('genre_precedence', 'genre_precedence'), ('entity_additions', 'entity_additions'), ('iso_3166_qids', 'iso_3166_qids'), ('genre_retirement_wave_approvals', 'genre_retirement_wave_approvals'), ('location_aliases', 'location_aliases'), ('entity_exclusions', 'entity_exclusions'), ('region_parent_overrides', 'region_parent_overrides'), ('entity_lineage_overrides', 'entity_lineage_overrides'), ('entity_succession_removals', 'entity_succession_removals'), ('historical_periods', 'historical_periods'), ('entity_period_splits', 'entity_period_splits'), ('federated_state_overrides', 'federated_state_overrides'), ('entity_time_span_overrides', 'entity_time_span_overrides'), ('region_overrides', 'region_overrides'), ('tradition_additions', 'tradition_additions'), ('tradition_exclusions', 'tradition_exclusions'), ('cultural_place_overrides', 'cultural_place_overrides'), ('tradition_placement_overrides', 'tradition_placement_overrides'), ('tradition_extra_places', 'tradition_extra_places'), ('genre_origins', 'genre_origins'), ('tradition_link_overrides', 'tradition_link_overrides')], max_length=64)),
                ('key', models.CharField(max_length=512)),
                ('values', models.JSONField(blank=True, default=dict)),
                ('reason', models.TextField(blank=True, default='')),
            ],
            options={
                'db_table': 'grow_curation_entry',
                'constraints': [models.UniqueConstraint(fields=('list_name', 'key'), name='curation_entry_list_name_key_unique')],
            },
        ),
        migrations.CreateModel(
            name='GenreCatalogueCount',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('genre_id', models.UUIDField(null=True)),
                ('tracks_count', models.PositiveBigIntegerField()),
            ],
            options={
                'db_table': 'grow_genre_catalogue_count',
                'constraints': [models.UniqueConstraint(condition=models.Q(('genre_id__isnull', False)), fields=('genre_id',), name='genre_catalogue_nonnull_unique'), models.UniqueConstraint(django.db.models.functions.comparison.Coalesce('genre_id', models.Value('00000000-0000-0000-0000-000000000000', output_field=models.UUIDField())), condition=models.Q(('genre_id__isnull', True)), name='genre_catalogue_null_unique')],
            },
        ),
        migrations.CreateModel(
            name='GenreClassificationParent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('child', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='classification_parent_links', to='grow.criteria')),
                ('parent', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='classification_child_links', to='grow.criteria')),
                ('type', models.CharField(choices=[('classification', 'Classification'), ('succession', 'Succession')], db_default='classification', max_length=16)),
            ],
            options={
                'db_table': 'grow_genre_classification_parent',
            },
        ),
        migrations.CreateModel(
            name='GenreClosure',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('scope', models.CharField(max_length=16)),
                ('ancestor', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='+', to='grow.criteria')),
                ('descendant', models.ForeignKey(db_index=False, on_delete=django.db.models.deletion.CASCADE, related_name='+', to='grow.criteria')),
                ('playlist', models.ForeignKey(db_index=False, on_delete=django.db.models.deletion.CASCADE, related_name='+', to='grow.criteriaplaylist')),
            ],
            options={
                'db_table': 'grow_genre_closure',
            },
        ),
        migrations.CreateModel(
            name='GenreEdgeRule',
            fields=[
                ('uuid', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False, unique=True)),
                ('created_on', models.DateTimeField(default=django.utils.timezone.now, editable=False)),
                ('updated_on', models.DateTimeField(null=True)),
                ('relation', models.CharField(choices=[('classification', 'Classification'), ('derivation', 'Derivation'), ('influence', 'Influence')], max_length=32)),
                ('item_id', models.CharField(max_length=512)),
                ('target_item_id', models.CharField(max_length=512)),
                ('action', models.CharField(choices=[('assert', 'Assert'), ('prohibit', 'Prohibit')], max_length=8)),
                ('reason', models.TextField(blank=True, default='')),
                ('decision_id', models.CharField(default=grow.model.curation.GenreEdgeRule.new_decision_id, max_length=255)),
            ],
            options={
                'db_table': 'grow_genre_edge_rule',
                'constraints': [models.UniqueConstraint(fields=('item_id', 'relation', 'target_item_id'), name='genre_edge_rule_triplet_unique', violation_error_message='A rule already exists for this item, relation and target'), models.UniqueConstraint(fields=('decision_id',), name='genre_edge_rule_decision_unique', violation_error_message='A rule already carries this decision_id'), models.CheckConstraint(condition=models.Q(('item_id', models.F('target_item_id')), _negated=True), name='genre_edge_rule_no_self_edge', violation_error_message="An item can't be its own parent"), models.CheckConstraint(condition=models.Q(('relation__in', ('classification', 'derivation', 'influence'))), name='genre_edge_rule_relation_valid', violation_error_message='Unknown relation'), models.CheckConstraint(condition=models.Q(('action__in', ('assert', 'prohibit'))), name='genre_edge_rule_action_valid', violation_error_message='Unknown action')],
            },
        ),
        migrations.CreateModel(
            name='CurationReviewItem',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('list_name', models.CharField(choices=[('genre_additions', 'genre_additions'), ('capitalized_words', 'capitalized_words'), ('duplicate_genres', 'duplicate_genres'), ('indigenous_to_exclusions', 'indigenous_to_exclusions'), ('label_overrides', 'label_overrides'), ('forced_global_genres', 'forced_global_genres'), ('out_of_scope_genres', 'out_of_scope_genres'), ('overview_reclassifications', 'overview_reclassifications'), ('global_roots', 'global_roots'), ('regional_anchorings', 'regional_anchorings'), ('place_anchorings', 'place_anchorings'), ('genre_merges', 'genre_merges'), ('regional_overview_types', 'regional_overview_types'), ('synthetic_overview_resolutions', 'synthetic_overview_resolutions'), ('technique_genres', 'technique_genres'), ('theme_genres', 'theme_genres'), ('umbrella_non_stylistic_genres', 'umbrella_non_stylistic_genres'), ('umbrella_stylistic_genres', 'umbrella_stylistic_genres'), ('global_genre_scene', 'global_genre_scene'), ('accepted_non_genre_tags', 'accepted_non_genre_tags'), ('musicbrainz_free_genre_tags', 'musicbrainz_free_genre_tags'), ('global_genre_pop_side', 'global_genre_pop_side'), ('genre_alias', 'genre_alias'), ('genre_disambiguation', 'genre_disambiguation'), ('genre_disambiguation_context', 'genre_disambiguation_context'), ('song_genre', 'song_genre'), ('recording_youtube_video', 'recording_youtube_video'), ('essential_songs', 'essential_songs'), ('summary_overrides', 'summary_overrides'), ('genre_precedence', 'genre_precedence'), ('entity_additions', 'entity_additions'), ('iso_3166_qids', 'iso_3166_qids'), ('genre_retirement_wave_approvals', 'genre_retirement_wave_approvals'), ('location_aliases', 'location_aliases'), ('entity_exclusions', 'entity_exclusions'), ('region_parent_overrides', 'region_parent_overrides'), ('entity_lineage_overrides', 'entity_lineage_overrides'), ('entity_succession_removals', 'entity_succession_removals'), ('historical_periods', 'historical_periods'), ('entity_period_splits', 'entity_period_splits'), ('federated_state_overrides', 'federated_state_overrides'), ('entity_time_span_overrides', 'entity_time_span_overrides'), ('region_overrides', 'region_overrides'), ('tradition_additions', 'tradition_additions'), ('tradition_exclusions', 'tradition_exclusions'), ('cultural_place_overrides', 'cultural_place_overrides'), ('tradition_placement_overrides', 'tradition_placement_overrides'), ('tradition_extra_places', 'tradition_extra_places'), ('genre_origins', 'genre_origins'), ('tradition_link_overrides', 'tradition_link_overrides')], max_length=64, null=True)),
                ('key', models.CharField(max_length=512, null=True)),
                ('column', models.CharField(choices=[('context_item_id', 'context_item_id'), ('expression_item_id', 'expression_item_id'), ('genre_item_id', 'genre_item_id'), ('item_id', 'item_id'), ('over_item_id', 'over_item_id'), ('overview_item_id', 'overview_item_id'), ('pop_child_item_id', 'pop_child_item_id'), ('replacement_item_id', 'replacement_item_id'), ('root_item_id', 'root_item_id'), ('source_item_id', 'source_item_id'), ('style_item_id', 'style_item_id'), ('target_item_id', 'target_item_id')], max_length=32)),
                ('item_id', models.TextField()),
                ('reason', models.TextField(choices=[('redirect_conflict', 'Redirect Conflict'), ('missing', 'Missing'), ('not_in_tree', 'Not In Tree'), ('invalid_rule', 'Invalid Rule'), ('unreached_genre', 'Unreached Genre'), ('synthetic_overview_superseded', 'Synthetic Overview Superseded'), ('synthetic_overview_orphaned', 'Synthetic Overview Orphaned'), ('synthetic_overview_renamed', 'Synthetic Overview Renamed'), ('genre_not_in_graph', 'Genre Not In Graph'), ('overview_name_ambiguous', 'Overview Name Ambiguous'), ('classification_cardinality', 'Classification Cardinality'), ('unexpected_root', 'Unexpected Root'), ('missing_root', 'Missing Root'), ('alias_target_missing', 'Alias Target Missing'), ('alias_target_ineligible', 'Alias Target Ineligible'), ('alias_source_auto_resolved', 'Alias Source Auto Resolved'), ('redundant_place_anchor', 'Redundant Place Anchor'), ('unknown_place_anchor', 'Unknown Place Anchor'), ('unknown_origin_place', 'Unknown Origin Place')])),
                ('target_item_id', models.TextField(null=True)),
                ('reported_on', models.DateTimeField(auto_now_add=True)),
                ('evidence', models.JSONField(null=True)),
                ('rule', models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name='review_items', to='grow.genreedgerule')),
            ],
            options={
                'db_table': 'grow_curation_review_item',
            },
        ),
        migrations.CreateModel(
            name='GenreEdition',
            fields=[
                ('number', models.PositiveIntegerField(primary_key=True, serialize=False)),
                ('rules_version', models.CharField(max_length=64)),
                ('published_on', models.DateTimeField(auto_now_add=True)),
                ('changeset', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='genre_edition', to='grow.changeset')),
                ('content', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='grow.referencecontent')),
            ],
            options={
                'db_table': 'grow_genre_edition',
            },
        ),
        migrations.AddField(
            model_name='changeset',
            name='base_genre_edition',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='grow.genreedition'),
        ),
        migrations.CreateModel(
            name='GenreLocation',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('kind', models.CharField(choices=[('origin', 'origin'), ('anchor', 'anchor')], max_length=16)),
                ('place_id', models.CharField(max_length=255)),
                ('sources', models.JSONField()),
                ('genre', models.ForeignKey(db_index=False, on_delete=django.db.models.deletion.CASCADE, related_name='locations', to='grow.criteria')),
            ],
            options={
                'db_table': 'grow_genre_location',
            },
        ),
        migrations.CreateModel(
            name='GenreMembershipCount',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('genre_id', models.UUIDField(null=True)),
                ('tracks_count', models.PositiveBigIntegerField()),
                ('playlist', models.ForeignKey(on_delete=django.db.models.deletion.DO_NOTHING, to='the_music_tree_genre_kit.playlist')),
            ],
            options={
                'db_table': 'grow_genre_membership_count',
            },
        ),
        migrations.CreateModel(
            name='GenreRegion',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('is_inherited', models.BooleanField()),
                ('genre', models.ForeignKey(db_index=False, on_delete=django.db.models.deletion.CASCADE, related_name='region_links', to='grow.criteria')),
                ('region', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='+', to='grow.criteria')),
            ],
            options={
                'db_table': 'grow_genre_region',
            },
        ),
        migrations.CreateModel(
            name='GenreSelectionAdjustment',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('node_id', models.BigIntegerField(null=True)),
                ('country', models.CharField(max_length=2)),
                ('adjustment', models.BigIntegerField()),
            ],
            options={
                'db_table': 'grow_genre_selection_adjustment',
                'indexes': [models.Index(fields=['country'], name='genre_adj_country_lookup')],
                'constraints': [models.UniqueConstraint(fields=('node_id', 'country'), name='genre_selection_country', nulls_distinct=False)],
            },
        ),
        migrations.CreateModel(
            name='GenreSelectionCount',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('node_id', models.BigIntegerField(null=True)),
                ('catalogue', models.PositiveBigIntegerField()),
                ('unknown_playable', models.PositiveBigIntegerField()),
                ('default_playable', models.PositiveBigIntegerField()),
            ],
            options={
                'db_table': 'grow_genre_selection_count',
                'constraints': [models.UniqueConstraint(fields=('node_id',), name='genre_selection_node', nulls_distinct=False), models.CheckConstraint(condition=models.Q(('default_playable__lte', models.F('unknown_playable')), ('unknown_playable__lte', models.F('catalogue'))), name='genre_selection_playable_range')],
            },
        ),
        migrations.CreateModel(
            name='GenreTmtIdRedirect',
            fields=[
                ('tmt_id', models.CharField(max_length=16, primary_key=True, serialize=False)),
                ('genre', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='tmt_id_redirects', to='grow.criteria')),
            ],
            options={
                'db_table': 'grow_genre_tmt_id_redirect',
            },
        ),
        migrations.CreateModel(
            name='HistoryEntry',
            fields=[
                ('uuid', models.UUIDField(default=uuid.uuid7, editable=False, primary_key=True, serialize=False, unique=True)),
                ('created_on', models.DateTimeField(default=django.utils.timezone.now, editable=False)),
                ('updated_on', models.DateTimeField(null=True)),
                ('content_uuid', models.UUIDField(db_column='object_pk')),
                ('action', models.CharField(choices=[('created', 'Created'), ('parent_changed', 'Parent changed'), ('renamed', 'Renamed'), ('side_changed', 'Side changed'), ('excluded', 'Excluded'), ('genre_changed', 'Genre changed'), ('updated', 'Updated'), ('deleted', 'Deleted'), ('name_conflict_resolved', 'Name conflict resolved'), ('root_accepted', 'Root accepted')], max_length=32)),
                ('old_value', models.TextField(blank=True, null=True)),
                ('new_value', models.TextField(blank=True, null=True)),
                ('content_type', the_music_tree_api_kit.field.foreign_key.AppForeignKey.AppForeignKey(on_delete=django.db.models.deletion.CASCADE, to='contenttypes.contenttype')),
                ('actor', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='history_actions', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'History Entry',
                'verbose_name_plural': 'History Entries',
                'db_table': 'grow_history_entry',
            },
        ),
        migrations.CreateModel(
            name='ImportPart',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('stream', models.TextField()),
                ('part', models.PositiveIntegerField()),
                ('row_count', models.PositiveBigIntegerField()),
                ('sha256', models.CharField(max_length=64)),
                ('run', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='parts', to='grow.bulkimportrun')),
            ],
            options={
                'db_table': 'grow_import_part',
            },
        ),
        migrations.CreateModel(
            name='ImportRun',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('kind', models.TextField(choices=[('global_tree', 'Global Tree'), ('regional_tree', 'Regional Tree'), ('genre_graph', 'Genre Graph'), ('songs', 'Songs'), ('artists', 'Artists'), ('unresolved_genre_tags', 'Unresolved Genre Tags'), ('genealogy', 'Genealogy'), ('region_map', 'Region Map')])),
                ('imported_on', models.DateTimeField(auto_now_add=True)),
                ('count', models.PositiveIntegerField()),
                ('skipped_count', models.PositiveIntegerField(null=True)),
                ('step_timings', models.JSONField(null=True)),
            ],
            options={
                'db_table': 'grow_import_run',
                'indexes': [models.Index(fields=['kind', '-imported_on'], name='grow_import_run_kind_idx')],
            },
        ),
        migrations.CreateModel(
            name='GenealogySnapshot',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('document', models.JSONField()),
                ('checksum', models.CharField(max_length=64)),
                ('import_run', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='genealogy_snapshots', to='grow.importrun')),
            ],
            options={
                'db_table': 'grow_genealogy_snapshot',
                'ordering': ['-created_at', '-pk'],
            },
        ),
        migrations.CreateModel(
            name='ManualPlaylist',
            fields=[
                ('playlist', the_music_tree_api_kit.field.foreign_key.PrivateOneToOneField.PrivateOneToOneField(on_delete=django.db.models.deletion.CASCADE, parent_link=True, primary_key=True, related_name='manual_playlist', serialize=False, to='the_music_tree_genre_kit.playlist')),
                ('_name', the_music_tree_api_kit.field.AppCharField(db_column='name', max_length=256)),
            ],
            options={
                'verbose_name': 'Manual Playlist',
                'verbose_name_plural': 'Manual Playlists',
                'db_table': 'grow_manual_playlist',
                'indexes': [models.Index(fields=['_name'], name='manual_playlist_name_idx')],
                'constraints': [models.CheckConstraint(condition=models.Q(('_name', ''), _negated=True), name='manual_playlist_non_empty_name')],
            },
            bases=('the_music_tree_genre_kit.playlist', models.Model),
        ),
        migrations.CreateModel(
            name='PipelineRunRequest',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('uuid', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('status', models.TextField(choices=[('queued', 'Queued'), ('running', 'Running'), ('succeeded', 'Succeeded'), ('failed', 'Failed'), ('superseded', 'Superseded'), ('cancelled', 'Cancelled'), ('expired', 'Expired')], default='queued')),
                ('stage', models.TextField(choices=[('fetching_rules', 'Fetching Rules'), ('ingesting_discogs', 'Ingesting Discogs'), ('ingesting_musicbrainz', 'Ingesting Musicbrainz'), ('ingesting_wikidata', 'Ingesting Wikidata'), ('ingesting_geohistory', 'Ingesting Geohistory'), ('building_songs', 'Building Songs'), ('building_genres', 'Building Genres'), ('matching_songs', 'Matching Songs'), ('building_gold', 'Building Gold'), ('importing_tree', 'Importing Tree'), ('importing_graph', 'Importing Graph'), ('uploading_songs', 'Uploading Songs'), ('merging_songs', 'Merging Songs'), ('uploading_artists', 'Uploading Artists'), ('merging_artists', 'Merging Artists'), ('uploading_region_map', 'Uploading Region Map'), ('merging_region_map', 'Merging Region Map')], null=True)),
                ('stage_current', models.PositiveIntegerField(null=True)),
                ('stage_total', models.PositiveIntegerField(null=True)),
                ('error', models.TextField(null=True)),
                ('requested_on', models.DateTimeField(auto_now_add=True)),
                ('started_on', models.DateTimeField(null=True)),
                ('finished_on', models.DateTimeField(null=True)),
                ('kind', models.TextField(choices=[('curation', 'Curation'), ('full', 'Full'), ('sync', 'Sync'), ('sync_artists', 'Sync Artists')])),
                ('heartbeat_on', models.DateTimeField(null=True)),
                ('cancel_requested_on', models.DateTimeField(null=True)),
                ('trigger', models.TextField(choices=[('manual', 'Manual'), ('scheduled', 'Scheduled')])),
                ('requested_by', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('step_telemetry', models.JSONField(null=True)),
                ('artists_snapshot_sha256', models.CharField(max_length=64, null=True)),
                ('manifest_sha256', models.CharField(max_length=64, null=True)),
                ('songs_snapshot_sha256', models.CharField(max_length=64, null=True)),
                ('source_run', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='artist_recoveries', to='grow.pipelinerunrequest')),
            ],
            options={
                'db_table': 'grow_pipeline_run_request',
            },
        ),
        migrations.CreateModel(
            name='ImportAttempt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('run_id', models.BigIntegerField(db_index=True)),
                ('task_id', models.TextField(db_index=True)),
                ('kind', models.TextField()),
                ('mode', models.TextField()),
                ('attempt', models.PositiveIntegerField()),
                ('state', models.TextField(choices=[('queued', 'Queued'), ('running', 'Running'), ('committing', 'Committing'), ('cleaning_up', 'Cleaning Up'), ('succeeded', 'Succeeded'), ('failed', 'Failed'), ('interrupted', 'Interrupted')], default='queued')),
                ('queued_at', models.DateTimeField(auto_now_add=True)),
                ('started_at', models.DateTimeField(null=True)),
                ('finished_at', models.DateTimeField(db_index=True, null=True)),
                ('step', models.TextField(null=True)),
                ('step_started_at', models.DateTimeField(null=True)),
                ('last_progress_at', models.DateTimeField(null=True)),
                ('heartbeat_at', models.DateTimeField(null=True)),
                ('completed_steps', models.JSONField(default=list)),
                ('backend_pid', models.IntegerField(null=True)),
                ('backend_start', models.DateTimeField(null=True)),
                ('error', models.TextField(null=True)),
                ('result', models.JSONField(null=True)),
                ('data_applied', models.BooleanField(default=False)),
                ('worker_absent_since', models.DateTimeField(null=True)),
                ('pipeline_run_request', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='import_attempts', to='grow.pipelinerunrequest')),
                ('input_rows', models.BigIntegerField(null=True)),
                ('sql_samples', models.JSONField(default=list)),
                ('actor_id', models.IntegerField(null=True)),
            ],
            options={
                'db_table': 'grow_import_attempt',
            },
        ),
        migrations.AddField(
            model_name='bulkimportrun',
            name='pipeline_run_request',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='grow.pipelinerunrequest'),
        ),
        migrations.AddField(
            model_name='bulkimportrun',
            name='actor_id',
            field=models.IntegerField(null=True),
        ),
        migrations.CreateModel(
            name='Play',
            fields=[
                ('uuid', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False, unique=True)),
                ('created_on', models.DateTimeField(default=django.utils.timezone.now, editable=False)),
                ('updated_on', models.DateTimeField(null=True)),
                ('content_uuid', models.UUIDField(db_column='object_pk')),
                ('content_type', the_music_tree_api_kit.field.foreign_key.AppForeignKey.AppForeignKey(on_delete=django.db.models.deletion.CASCADE, to='contenttypes.contenttype')),
            ],
            options={
                'verbose_name': 'Play',
                'verbose_name_plural': 'Plays',
                'db_table': 'grow_play',
            },
        ),
        migrations.CreateModel(
            name='ReferenceOwnership',
            fields=[
                ('domain', models.CharField(choices=[('places', 'Places'), ('genres', 'Genres'), ('tags', 'Tags')], max_length=16, primary_key=True, serialize=False)),
                ('owner', models.CharField(choices=[('pipeline', 'Pipeline'), ('grow', 'Grow')], max_length=16)),
            ],
            options={
                'db_table': 'grow_reference_ownership',
                'constraints': [models.CheckConstraint(condition=models.Q(('domain__in', ['places', 'genres', 'tags'])), name='reference_ownership_domain'), models.CheckConstraint(condition=models.Q(('owner__in', ['pipeline', 'grow'])), name='reference_ownership_owner')],
            },
        ),
        migrations.CreateModel(
            name='RegionEdition',
            fields=[
                ('number', models.PositiveIntegerField(primary_key=True, serialize=False)),
                ('rules_version', models.CharField(max_length=64)),
                ('published_on', models.DateTimeField(auto_now_add=True)),
                ('changeset', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='region_edition', to='grow.changeset')),
                ('content', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='grow.referencecontent')),
            ],
            options={
                'db_table': 'grow_region_edition',
            },
        ),
        migrations.CreateModel(
            name='ReferenceState',
            fields=[
                ('id', models.PositiveSmallIntegerField(default=1, primary_key=True, serialize=False)),
                ('current_genre', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='grow.genreedition')),
                ('current_region', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='grow.regionedition')),
            ],
            options={
                'db_table': 'grow_reference_state',
            },
        ),
        migrations.AddField(
            model_name='genreedition',
            name='region_edition',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='genre_editions', to='grow.regionedition'),
        ),
        migrations.AddField(
            model_name='changeset',
            name='base_region_edition',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='grow.regionedition'),
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
            migrations.CreateModel(
                name='RegionMapFileStaging',
                fields=[
                    ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                    ('run_id', models.BigIntegerField()),
                    ('part', models.PositiveIntegerField()),
                    ('path', models.TextField()),
                    ('sha256', models.CharField(max_length=64)),
                    ('body', models.BinaryField()),
                ],
                options={
                    'db_table': 'grow_region_map_file_staging',
                    'indexes': [models.Index(fields=['run_id', 'part'], name='grow_region_staging_run_idx')],
                },
            ),
            ]
        ),
        migrations.CreateModel(
            name='RegionMapSnapshot',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_on', models.DateTimeField(auto_now_add=True)),
                ('checksum', models.CharField(max_length=64, unique=True)),
                ('import_run', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='region_map_snapshots', to='grow.importrun')),
            ],
            options={
                'db_table': 'grow_region_map_snapshot',
                'ordering': ['-created_on', '-pk'],
            },
        ),
        migrations.CreateModel(
            name='Revision',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('object_type', models.CharField(max_length=64)),
                ('object_id', models.CharField(max_length=255)),
                ('before', models.JSONField(null=True)),
                ('after', models.JSONField()),
                ('changeset', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='revisions', to='grow.changeset')),
            ],
            options={
                'db_table': 'grow_reference_revision',
            },
        ),
        migrations.CreateModel(
            name='SongSearch',
            fields=[
                ('track', models.OneToOneField(db_constraint=False, on_delete=django.db.models.deletion.CASCADE, primary_key=True, related_name='search', serialize=False, to='grow.song')),
                ('document', django.contrib.postgres.search.SearchVectorField()),
                ('title_key', models.TextField()),
                ('has_genre', models.BooleanField()),
                ('playable', models.BooleanField()),
                ('rank_score', models.IntegerField()),
            ],
            options={
                'db_table': 'grow_song_search',
            },
        ),
        migrations.CreateModel(
            name='ArtistSong',
            fields=[
                ('title', models.TextField()),
                ('album_year', models.SmallIntegerField(null=True)),
                ('artist', models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.CASCADE, related_name='+', to='grow.artist')),
                ('song', models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.CASCADE, related_name='+', to='grow.song')),
                ('pk', models.CompositePrimaryKey('artist', 'song', blank=True, editable=False, primary_key=True, serialize=False)),
            ],
            options={
                'db_table': 'grow_artist_song',
            },
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
            migrations.CreateModel(
                name='SongAssignmentStaging',
                fields=[
                    ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                    ('run_id', models.BigIntegerField()),
                    ('part', models.PositiveIntegerField()),
                    ('musicbrainz_recording_id', models.UUIDField()),
                    ('assignments', models.JSONField()),
                ],
                options={
                    'db_table': 'grow_song_assignment_staging',
                    'indexes': [models.Index(fields=['run_id', 'part'], name='grow_assign_stage_run_part_idx'), models.Index(fields=['run_id', 'musicbrainz_recording_id'], name='grow_assign_stage_run_mbid_idx')],
                },
            ),
            ]
        ),
        migrations.CreateModel(
            name='SongGenreUndo',
            fields=[
                ('token', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('entries', models.JSONField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('actor', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='+', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'db_table': 'grow_song_genre_undo',
            },
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
            migrations.CreateModel(
                name='SongImportStaging',
                fields=[
                    ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                    ('run_id', models.BigIntegerField()),
                    ('part', models.PositiveIntegerField()),
                    ('musicbrainz_recording_id', models.UUIDField()),
                    ('title', models.TextField()),
                    ('artist', models.TextField()),
                    ('youtube_video_id', models.TextField(null=True)),
                    ('youtube_unplayable_reason', models.TextField(null=True)),
                    ('genre_name', models.TextField(null=True)),
                    ('artist_musicbrainz_id', models.UUIDField(null=True)),
                    ('first_release_year', models.PositiveSmallIntegerField(null=True)),
                    ('youtube_view_count', models.PositiveBigIntegerField(null=True)),
                    ('genre_wikidata_id', models.TextField(null=True)),
                    ('recording_count', models.PositiveIntegerField(null=True)),
                    ('youtube_region_restriction', models.JSONField(blank=True, null=True)),
                ],
                options={
                    'db_table': 'grow_song_import_staging',
                    'indexes': [models.Index(fields=['run_id', 'part'], name='grow_song_staging_run_part_idx')],
                },
            ),
            ]
        ),
        migrations.CreateModel(
            name='SourceDifference',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('object_id', models.CharField(max_length=255)),
                ('object_label', models.TextField(null=True)),
                ('object_kind', models.TextField(null=True)),
                ('field', models.CharField(max_length=64)),
                ('source', models.CharField(max_length=64)),
                ('source_value', models.TextField(null=True)),
                ('suggested_value', models.TextField(null=True)),
                ('reference_value', models.TextField(null=True)),
                ('value_label', models.TextField(null=True)),
                ('report', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='differences', to='grow.sourcedifferencereport')),
            ],
            options={
                'db_table': 'grow_source_difference',
            },
        ),
        migrations.CreateModel(
            name='UserProfile',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('pseudo', models.CharField(max_length=64, unique=True)),
                ('user', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='profile', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'db_table': 'grow_user_profile',
            },
        ),
        migrations.CreateModel(
            name='WorkerJob',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('kind', models.CharField(choices=[('import', 'Import'), ('song_search', 'Song Search'), ('artist_song', 'Artist Song'), ('staging_purge', 'Staging Purge')], max_length=16)),
                ('state', models.CharField(choices=[('pending', 'Pending'), ('dispatched', 'Dispatched'), ('succeeded', 'Succeeded'), ('failed', 'Failed')], default='pending', max_length=10)),
                ('phase', models.CharField(choices=[('apply', 'Apply'), ('finalize', 'Finalize')], max_length=8, null=True)),
                ('queued_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('original_job_id', models.BigIntegerField(null=True)),
                ('dispatch_count', models.PositiveIntegerField(default=0)),
                ('dispatched_at', models.DateTimeField(null=True)),
                ('finished_at', models.DateTimeField(null=True)),
                ('reason', models.CharField(blank=True, max_length=48)),
                ('import_attempt', models.OneToOneField(null=True, on_delete=django.db.models.deletion.CASCADE, to='grow.importattempt')),
            ],
            options={
                'db_table': 'grow_worker_job',
            },
        ),
        migrations.CreateModel(
            name='ArtistAlias',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.TextField()),
                ('artist', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='aliases', to='grow.artist')),
                ('folded_name', models.GeneratedField(db_persist=True, expression=models.Func(models.F('name'), function='grow_search_norm'), output_field=models.TextField())),
            ],
            options={
                'db_table': 'grow_artist_alias',
                'constraints': [models.UniqueConstraint(fields=('artist', 'name'), name='grow_artist_alias_unique')],
            },
        ),
        migrations.CreateModel(
            name='ArtistLink',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('kind', models.TextField(choices=[('official', 'Official'), ('wikipedia', 'Wikipedia'), ('wikidata', 'Wikidata'), ('spotify', 'Spotify'), ('youtube', 'Youtube'), ('bandcamp', 'Bandcamp'), ('soundcloud', 'Soundcloud'), ('discogs', 'Discogs'), ('social', 'Social')])),
                ('url', models.TextField()),
                ('artist', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='links', to='grow.artist')),
            ],
            options={
                'db_table': 'grow_artist_link',
                'constraints': [models.UniqueConstraint(fields=('artist', 'kind', 'url'), name='grow_artist_link_unique')],
            },
        ),
        migrations.AddField(
            model_name='song',
            name='membership_genre',
            field=models.ForeignKey(db_column='genre_id', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='grow.genre'),
        ),
        migrations.CreateModel(
            name='GenreEssentialSong',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('genre', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='grow.genre')),
                ('song', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='grow.song')),
                ('position', models.PositiveIntegerField()),
            ],
            options={
                'db_table': 'grow_genre_essential_songs',
                'ordering': ['position'],
            },
        ),
        migrations.AddField(
            model_name='genre',
            name='essential_songs',
            field=the_music_tree_api_kit.field.foreign_key.PrivateManyToManyField.PrivateManyToManyField(blank=True, related_name='essential_genres', through='grow.GenreEssentialSong', to='grow.song'),
        ),
        migrations.AddIndex(
            model_name='criteriaplaylist',
            index=models.Index(fields=['criteria'], name='crit_playlist_criteria_idx'),
        ),
        migrations.AddConstraint(
            model_name='genreclassificationparent',
            constraint=models.UniqueConstraint(fields=('child', 'parent'), name='graph_classification_parent_unique'),
        ),
        migrations.AddConstraint(
            model_name='genreclassificationparent',
            constraint=models.CheckConstraint(condition=models.Q(('type__in', ['classification', 'succession'])), name='graph_classification_parent_type'),
        ),
        migrations.AddIndex(
            model_name='genreclosure',
            index=models.Index(condition=models.Q(('scope', 'classification')), fields=['descendant'], name='genre_closure_classified_idx'),
        ),
        migrations.AddConstraint(
            model_name='genreclosure',
            constraint=models.UniqueConstraint(fields=('playlist', 'scope', 'descendant'), name='genre_closure_unique'),
        ),
        migrations.AddConstraint(
            model_name='curationreviewitem',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('rule__isnull', False), ('list_name__isnull', True), ('key__isnull', True)), models.Q(('rule__isnull', True), ('list_name__isnull', False), ('key__isnull', False)), models.Q(('rule__isnull', True), ('list_name__isnull', True), ('key__isnull', True), models.Q(('reason__startswith', 'synthetic_overview_'), ('reason__in', ['genre_not_in_graph', 'classification_cardinality', 'overview_name_ambiguous', 'unexpected_root', 'missing_root']), _connector='OR')), _connector='OR'), name='curation_review_item_rule_xor_list_key'),
        ),
        migrations.AddConstraint(
            model_name='genrelocation',
            constraint=models.UniqueConstraint(fields=('genre', 'kind', 'place_id'), name='genre_location_unique'),
        ),
        migrations.AddConstraint(
            model_name='genremembershipcount',
            constraint=models.UniqueConstraint(condition=models.Q(('genre_id__isnull', False)), fields=('playlist', 'genre_id'), name='genre_membership_nonnull_unique'),
        ),
        migrations.AddConstraint(
            model_name='genremembershipcount',
            constraint=models.UniqueConstraint(condition=models.Q(('genre_id__isnull', True)), fields=('playlist',), name='genre_membership_null_unique'),
        ),
        migrations.AddConstraint(
            model_name='genreregion',
            constraint=models.UniqueConstraint(fields=('genre', 'region'), name='genre_region_unique'),
        ),
        migrations.AddIndex(
            model_name='historyentry',
            index=models.Index(fields=['content_type', 'content_uuid', 'created_on'], name='grow_history_content_idx'),
        ),
        migrations.AddConstraint(
            model_name='importpart',
            constraint=models.UniqueConstraint(fields=('run', 'stream', 'part'), name='grow_import_part_unique'),
        ),
        migrations.AddConstraint(
            model_name='pipelinerunrequest',
            constraint=models.UniqueConstraint(models.Value(True, output_field=models.BooleanField()), condition=models.Q(('status__in', ['queued', 'running'])), name='pipeline_run_request_single_active'),
        ),
        migrations.AddConstraint(
            model_name='importattempt',
            constraint=models.UniqueConstraint(fields=('run_id', 'attempt'), name='grow_import_attempt_unique'),
        ),
        migrations.AddConstraint(
            model_name='bulkimportrun',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('expected_parts__isnull', True), ('graph_revision__isnull', True), ('membership_revision__isnull', True)), models.Q(('expected_parts__isnull', False), ('graph_revision__isnull', False), ('kind', 'songs'), ('membership_revision__isnull', False)), models.Q(('expected_parts__isnull', False), ('graph_revision__isnull', True), ('kind', 'artists'), ('membership_revision__isnull', True)), _connector='OR'), name='grow_import_review_metadata_complete'),
        ),
        migrations.AddIndex(
            model_name='play',
            index=models.Index(fields=['content_type', 'content_uuid'], name='grow_play_content_caa0d0_idx'),
        ),
        migrations.AddConstraint(
            model_name='referencestate',
            constraint=models.CheckConstraint(condition=models.Q(('id', 1)), name='reference_state_singleton'),
        ),
        migrations.AddConstraint(
            model_name='referencestate',
            constraint=models.CheckConstraint(condition=models.Q(('current_genre__isnull', True), ('current_region__isnull', False), _connector='OR'), name='reference_state_genre_needs_region'),
        ),
        migrations.AddConstraint(
            model_name='changeset',
            constraint=models.CheckConstraint(condition=models.Q(('origin', 'import'), ('author__isnull', False), _connector='OR'), name='reference_changeset_author'),
        ),
        migrations.AddConstraint(
            model_name='changeset',
            constraint=models.CheckConstraint(condition=models.Q(('reason', ''), _negated=True), name='reference_changeset_reason'),
        ),
        migrations.AddConstraint(
            model_name='changeset',
            constraint=models.CheckConstraint(condition=models.Q(('status__in', ['draft', 'published', 'abandoned'])), name='reference_changeset_status'),
        ),
        migrations.AddConstraint(
            model_name='changeset',
            constraint=models.CheckConstraint(condition=models.Q(('origin__in', ['manual', 'proposal', 'import', 'revert'])), name='reference_changeset_origin'),
        ),
        migrations.AddConstraint(
            model_name='changeset',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('origin', 'revert'), ('reverts__isnull', False)), models.Q(models.Q(('origin', 'revert'), _negated=True), ('reverts__isnull', True)), _connector='OR'), name='reference_changeset_reverts'),
        ),
        migrations.AddIndex(
            model_name='revision',
            index=models.Index(fields=['object_type', 'object_id'], name='reference_revision_object'),
        ),
        migrations.AddConstraint(
            model_name='revision',
            constraint=models.UniqueConstraint(fields=('changeset', 'object_type', 'object_id'), name='reference_revision_unique_object'),
        ),
        migrations.AddIndex(
            model_name='songsearch',
            index=models.Index(fields=['-rank_score', 'track'], name='grow_song_search_rank_idx'),
        ),
        migrations.AddIndex(
            model_name='workerjob',
            index=models.Index(fields=['state', 'queued_at', 'id'], name='grow_worker_job_queue'),
        ),
        migrations.AddConstraint(
            model_name='workerjob',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('import_attempt__isnull', False), ('kind', 'import'), ('phase__in', ('apply', 'finalize')), ('phase__isnull', False)), models.Q(('import_attempt__isnull', True), ('kind__in', ('song_search', 'artist_song', 'staging_purge')), ('phase__isnull', True)), _connector='OR'), name='grow_worker_job_shape'),
        ),
        migrations.AddConstraint(
            model_name='workerjob',
            constraint=models.UniqueConstraint(condition=models.Q(('import_attempt__isnull', True), ('state', 'pending')), fields=('kind',), name='grow_worker_job_one_pending_maintenance'),
        ),
        migrations.AddIndex(
            model_name='song',
            index=models.Index(condition=models.Q(('youtube_region_restriction__mode', 'allowed'), ('youtube_region_restriction__mode', 'blocked'), _connector='OR'), fields=['track'], include=('youtube_region_restriction',), name='grow_song_restricted_idx'),
        ),
        migrations.AddIndex(
            model_name='song',
            index=models.Index(condition=models.Q(('youtube_unplayable_reason__isnull', True), ('youtube_video_id__isnull', False)), fields=['membership_genre', 'track'], include=('youtube_region_restriction',), name='grow_song_playable_genre_idx'),
        ),
        migrations.AddConstraint(
            model_name='genreessentialsong',
            constraint=models.UniqueConstraint(fields=('genre', 'song'), name='grow_genre_essential_song_unique'),
        ),
        migrations.AddConstraint(
            model_name='genreessentialsong',
            constraint=models.UniqueConstraint(fields=('genre', 'position'), name='grow_genre_essential_position_unique'),
        ),
        migrations.AddConstraint(
            model_name='genre',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('image_license__isnull', False), ('image_page_url__isnull', False), ('image_url__isnull', False)), models.Q(('image_author__isnull', True), ('image_license__isnull', True), ('image_license_url__isnull', True), ('image_page_url__isnull', True), ('image_url__isnull', True)), _connector='OR'), name='grow_genre_image_complete'),
        ),
        migrations.RunPython(install),
    ]
