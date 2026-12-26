from typing import Any
from uuid import UUID

from django.contrib.contenttypes.models import ContentType
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from the_music_tree_api_kit.serializer.field.foreign_key.PrivateUuidField import PrivateUuidField

from grow.model.ContentObjectFields import ContentObjectFields
from grow.model.song.Song import Song


@extend_schema_field(OpenApiTypes.UUID)
class PrivateContentUuidField(PrivateUuidField):
    """
    Special case of PrivateUuidField that allows references to either Playlists or Tracks.
    Used when a field can accept either type of content.

    This field is used when:
    1. The UUID could point to either a Playlist or Track
    2. Both model types are treated as valid options
    3. The referenced object must belong to the current user

    Example:
        class PlaySerializer(serializers.ModelSerializer):
            content = PrivateContentUuidField()  # Can reference either model type
    """

    default_error_messages = {
        "invalid": "Invalid UUID format.",
        "does_not_exist": "Object with this UUID does not exist.",
        "no_request": "Request context is required.",
    }

    def __init__(self, **kwargs):
        # Set read_only=False since we handle writes
        kwargs["read_only"] = False
        super().__init__(**kwargs)
        # Initialize content type cache as None
        self._track_ct = None

    def _get_track_ct(self):
        if self._track_ct is None:
            self._track_ct = ContentType.objects.get_for_model(Song)
        return self._track_ct

    def to_internal_value(self, data: Any) -> dict[str, Any]:
        if data is None:
            return {ContentObjectFields.CONTENT_TYPE: None, ContentObjectFields.CONTENT: None}

        try:
            uuid = UUID(str(data))
        except ValueError, AttributeError, TypeError:
            self.fail("invalid")
            return {}  # Never reached due to fail()

        track = Song.objects.filter(uuid=uuid).first()
        if track:
            return {
                ContentObjectFields.CONTENT_TYPE: self._get_track_ct(),
                ContentObjectFields.CONTENT: track,
            }
        self.fail("does_not_exist")

        return {}  # Never reached due to fail()
