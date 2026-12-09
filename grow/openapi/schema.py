from typing import Any

from django.core.exceptions import ImproperlyConfigured
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.plumbing import force_instance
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

    def _map_basic_serializer(self, serializer: Any, direction: str) -> dict[str, Any]:
        schema = super()._map_basic_serializer(serializer, direction)
        if direction != "response":
            return schema
        # DRF emits every readable field. The required=False that ModelSerializer derives from a nullable or blank
        # model field describes the input, so only fields declared by hand keep their own required flag.
        declared = force_instance(serializer)._declared_fields
        generated = {name for name in schema["properties"] if name not in declared}
        schema["required"] = sorted({*schema.get("required", []), *generated})
        return schema
