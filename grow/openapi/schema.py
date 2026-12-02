from typing import Any

from django.core.exceptions import ImproperlyConfigured
from drf_spectacular.openapi import AutoSchema
from the_music_tree_api_kit.view.viewset.model.AppModelViewSet import AppModelViewSet

_WRITE_ACTIONS = frozenset({"create", "update", "partial_update"})


class GrowAutoSchema(AutoSchema):
    def get_response_serializers(self) -> Any:
        # AppModelViewSet answers create/update with its detailed serializer (api-kit _handle_post/_handle_update),
        # while get_serializer_class() returns the request serializer for those actions.
        view = self.view
        if isinstance(view, AppModelViewSet) and getattr(view, "action", None) in _WRITE_ACTIONS:
            if view.detailed_serializer_class is None:
                raise ImproperlyConfigured(f"{type(view).__name__} has no detailed_serializer_class.")
            return view.detailed_serializer_class
        return super().get_response_serializers()
