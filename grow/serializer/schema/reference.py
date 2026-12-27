"""Schemas of the reference endpoints, whose bodies are hand-built."""

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from grow.openapi.documents import object_schema
from grow.reference.domains import EditionKind
from grow.reference.errors import ReferenceCode
from grow.reference.models import Changeset
from grow.serializer.schema.common import paginated_serializer

REFERENCE_CODES = [code.value for code in ReferenceCode]
EDITION_KINDS = [kind.value for kind in EditionKind]

_SHA256 = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
_NUMBER = {"type": "integer", "minimum": 1, "maximum": 2147483647}
_OPTIONAL_NUMBER = {**_NUMBER, "type": ["integer", "null"]}
_BASE = object_schema({"regionEdition": _OPTIONAL_NUMBER, "genreEdition": _OPTIONAL_NUMBER})
_CHANGE = object_schema({"objectType": {"type": "string"}, "objectId": {"type": "string"}, "value": {"type": "object"}})
_WRITE = {"reason": {"type": "string"}, "base": _BASE, "changes": {"type": "array", "items": _CHANGE}}

CHANGESET_CREATE_SCHEMA = object_schema(_WRITE)
CHANGESET_UPDATE_SCHEMA = object_schema({**_WRITE, "contentSha256": _SHA256})
CHANGESET_PUBLISH_SCHEMA = object_schema({"contentSha256": _SHA256})


@extend_schema_field({"type": "object", "additionalProperties": True})
class ObjectValueField(serializers.DictField):
    pass


class EditionNumbersSerializer(serializers.Serializer):
    region_edition = serializers.IntegerField(allow_null=True)
    genre_edition = serializers.IntegerField(allow_null=True)


class RevisionSerializer(serializers.Serializer):
    object_type = serializers.CharField()
    object_id = serializers.CharField()
    before = ObjectValueField(allow_null=True)
    after = ObjectValueField()


class _ChangesetSerializer(serializers.Serializer):
    uuid = serializers.UUIDField()
    status = serializers.ChoiceField(choices=Changeset.Status.choices)
    origin = serializers.ChoiceField(choices=Changeset.Origin.choices)
    reason = serializers.CharField()
    author = serializers.CharField(allow_null=True, help_text="Pseudo; null for an import.")
    published_by = serializers.CharField(allow_null=True)
    created_on = serializers.DateTimeField()
    reverts = serializers.UUIDField(allow_null=True)
    base = EditionNumbersSerializer()
    region_edition = serializers.IntegerField(allow_null=True, help_text="Region edition this changeset published.")
    genre_edition = serializers.IntegerField(allow_null=True)


class ChangesetSummarySerializer(_ChangesetSerializer):
    revision_count = serializers.IntegerField()


class ChangesetDetailSerializer(_ChangesetSerializer):
    content_sha256 = serializers.CharField()
    revisions = RevisionSerializer(many=True)


ChangesetPageSerializer = paginated_serializer("ChangesetPageSerializer", ChangesetSummarySerializer)


class ConflictSerializer(serializers.Serializer):
    object_type = serializers.CharField()
    object_id = serializers.CharField()
    base = ObjectValueField(allow_null=True)
    current = ObjectValueField(allow_null=True)
    proposed = ObjectValueField()


class ProblemSerializer(serializers.Serializer):
    code = serializers.CharField()
    object_type = serializers.CharField()
    object_id = serializers.CharField()
    details = ObjectValueField()


class TouchedSerializer(serializers.Serializer):
    object_type = serializers.CharField()
    object_id = serializers.CharField()


class PreviewSerializer(serializers.Serializer):
    content_sha256 = serializers.CharField()
    conflicts = ConflictSerializer(many=True)
    problems = ProblemSerializer(many=True)
    touched = TouchedSerializer(many=True)
    songs_touched = serializers.IntegerField()
    region_changes = serializers.BooleanField()
    genre_changes = serializers.BooleanField()


class ReferenceErrorSerializer(serializers.Serializer):
    code = serializers.ChoiceField(choices=REFERENCE_CODES)
    message = serializers.CharField(required=False, help_text="What is wrong with a malformed body.")
    conflicts = ConflictSerializer(many=True, required=False)
    problems = ProblemSerializer(many=True, required=False)


class EditionRefSerializer(serializers.Serializer):
    number = serializers.IntegerField()
    sha256 = serializers.CharField()


class CreditSerializer(serializers.Serializer):
    credit = serializers.CharField()
    license = serializers.CharField()
    license_url = serializers.CharField(allow_null=True)
    source_url = serializers.CharField(allow_null=True)
    citation = serializers.CharField(allow_null=True)


class EditionSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=EDITION_KINDS)
    number = serializers.IntegerField()
    sha256 = serializers.CharField()
    rules_version = serializers.CharField()
    published_on = serializers.DateTimeField()
    changeset = serializers.UUIDField()
    region_edition = EditionRefSerializer(allow_null=True)
    licenses = CreditSerializer(many=True)
    size = serializers.IntegerField(help_text="Bytes of the canonical content.")
    is_current = serializers.BooleanField()


EditionPageSerializer = paginated_serializer("EditionPageSerializer", EditionSerializer)
