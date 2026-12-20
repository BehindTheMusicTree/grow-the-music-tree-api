from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.db import models
from rest_framework.request import Request

from the_music_tree_api_kit.private.get_request_owner import get_request_owner
from the_music_tree_api_kit.uuid.UuidModel import UuidModel

from ..AppUuidField import AppUuidField
from .ForeignKeyField import ForeignKeyField


class PrivateUuidField[T: models.Model](ForeignKeyField, AppUuidField):
    """
    Field for UUID-based foreign keys that require user ownership verification.
    Extends RelatedField for proper type handling while incorporating functionality
    from AppUuidField for UUID validation and ForeignKeyField for foreign key operations.

    Type Parameters:
        T: A Django model type that this field references

    This field ensures that:
    1. The value is a valid UUID (via AppUuidField)
    2. The referenced object exists and belongs to the request's owner (via ForeignKeyField)

    For standard single-model foreign keys with user ownership:
        class PlaylistSerializer(serializers.ModelSerializer):
            track = PrivateUuidField(queryset=UploadedTrack.objects.all())
    """

    def get_request_user(self) -> Any:
        request = self.context.get("request")
        if not isinstance(request, Request):
            raise ImproperlyConfigured("request must be a Request instance.")
        return get_request_owner(request)

    def get_scope_filters(self) -> dict[str, Any]:
        """Hook: the filters scoping the referenced rows. Override where the referenced model has no owner column."""
        return {"user": self.get_request_user()}

    def get_queryset(self) -> Any:
        self.additional_filters = self.get_scope_filters()
        return super().get_queryset()

    def to_internal_value(self, data: Any) -> UuidModel | None:
        if data in [None, ""] and self.allow_null:
            return None

        uuid = AppUuidField.to_internal_value(self, data)
        if uuid is None:
            return None

        return ForeignKeyField.to_internal_value(self, uuid)
