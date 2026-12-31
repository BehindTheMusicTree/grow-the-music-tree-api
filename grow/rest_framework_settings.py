import os

from django.core.exceptions import ImproperlyConfigured

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ("djangorestframework_camel_case.render.CamelCaseJSONRenderer",),
    "DEFAULT_PARSER_CLASSES": (
        "djangorestframework_camel_case.parser.CamelCaseJSONParser",
        "djangorestframework_camel_case.parser.CamelCaseMultiPartParser",
        "djangorestframework_camel_case.parser.CamelCaseFormParser",
    ),
    "DEFAULT_PERMISSION_CLASSES": ["grow.view.permission.IsAdminOrReadOnly.IsAdminOrReadOnly"],
    "DEFAULT_THROTTLE_RATES": {
        "artist-search": "120/min",
        "song-search": "120/min",
        "genre-search": "120/min",
        "songs-list": "120/min",
    },
    "DEFAULT_SCHEMA_CLASS": "grow.openapi.schema.GrowAutoSchema",
    "EXCEPTION_HANDLER": "grow.view.error.exception_handler.exception_handler",
}

# `row` holds a curation list's CSV columns, which stay snake_case on the wire.
JSON_CAMEL_CASE = {"JSON_UNDERSCOREIZE": {"ignore_fields": ("row",)}}

SPECTACULAR_SETTINGS = {
    "TITLE": "TheMusicTree grow API",
    # Static on purpose: a release bump must not stale the committed openapi.yaml.
    "VERSION": "1",
    "OAS_VERSION": "3.1.0",
    "PREPROCESSING_HOOKS": ["grow.openapi.hooks.drop_unimplemented_actions"],
    "ENUM_NAME_OVERRIDES": {
        "ReferenceCodeEnum": "grow.serializer.schema.reference.REFERENCE_CODES",
        "ReferenceEditionKindEnum": "grow.serializer.schema.reference.EDITION_KINDS",
        "ChangesetStatusEnum": "grow.reference.models.Changeset.Status",
        "ChangesetOriginEnum": "grow.reference.models.Changeset.Origin",
        "ImportRunStatusEnum": ["pending", "success", "failed"],
        "StateEnum": ["running", "succeeded", "failed", "cancelled"],
        "ImportAttemptStateEnum": "grow.bulk_import.ImportAttempt.ImportAttempt.State",
        "HistoryAction": "grow.model.history.HistoryAction.HistoryAction",
        "ImportRunModeEnum": "grow.bulk_import.BulkImportRun.BulkImportRun.Mode",
        "GenreEdgeActionEnum": "grow.model.curation.GenreEdgeRule.GenreEdgeRule.Action",
        "CurationListNameEnum": "grow.view.curation.CURATION_LIST_NAMES",
        "GenreRootRoleEnum": "grow.genre_graph.roots.ROOT_ROLES",
        "ClassificationEdgeTypeEnum": "grow.genre_graph.models.ClassificationEdgeType",
        "TypeEnum": "grow.model.artist.Artist.Artist.Type",
        "RoleEnum": ["admin", "viewer", "pipeline", "curator"],
        "ImportRunKindEnum": "grow.model.import_run.ImportRun.ImportRun.Kind",
        "PipelineRunKindEnum": "grow.model.pipeline_run.PipelineRunRequest.PipelineRunRequest.Kind",
        "PipelineRunStatusEnum": "grow.model.pipeline_run.PipelineRunRequest.PipelineRunRequest.Status",
        "CriteriaSide": "the_music_tree_genre_kit.criteria.CriteriaSide.CriteriaSide",
        "CriteriaScene": "the_music_tree_genre_kit.criteria.children.genre.CriteriaScene.CriteriaScene",
        "ArtistOriginSourceEnum": "grow.model.artist.Artist.Artist.OriginSource",
        "ArtistPlaceSourceEnum": "grow.model.artist_place.Source.Source",
        "ArtistPlaceRelationshipEnum": "grow.model.artist_place.Relationship.Relationship",
        "YoutubeUnplayableReason": "the_music_tree_genre_kit.track.YoutubeUnplayableReason.YoutubeUnplayableReason",
        "PipelineRunStageEnum": "grow.model.pipeline_run.PipelineRunRequest.PipelineRunRequest.Stage",
    },
    "SERVE_INCLUDE_SCHEMA": False,
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.contrib.djangorestframework_camel_case.camelize_serializer_fields",
        "grow.openapi.hooks.declare_nullable_enums",
        "drf_spectacular.hooks.postprocess_schema_enums",
        "grow.openapi.hooks.embed_wire_contracts",
    ],
    "CAMELIZE_NAMES": False,
}


def trusted_proxy_count() -> int:
    """Proxy hops in front of the app, read at startup: DRF takes the client address from X-Forwarded-For at this depth."""
    raw = os.environ.get("TRUSTED_PROXY_COUNT")
    # ASCII digits only: int() would also accept signs, whitespace and other Unicode digits.
    if raw is None or not raw.isascii() or not raw.isdigit():
        raise ImproperlyConfigured("TRUSTED_PROXY_COUNT must be a non-negative integer.")
    return int(raw)
