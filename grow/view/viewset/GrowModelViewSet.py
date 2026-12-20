from typing import Any

from rest_framework.request import Request
from rest_framework.serializers import Serializer
from the_music_tree_api_kit.base.BaseModel import BaseModel
from the_music_tree_api_kit.view.viewset.model.AppModelViewSet import AppModelViewSet

from grow.authentication.ApiKeyAuthentication import ApiKeyAuthentication
from grow.authentication.GoogleIdTokenAuthentication import GoogleIdTokenAuthentication
from grow.view.permission.IsAdminOrReadOnly import IsAdminOrReadOnly


class GrowModelViewSet[T: BaseModel](AppModelViewSet[T]):
    authentication_classes = [GoogleIdTokenAuthentication, ApiKeyAuthentication]
    permission_classes = [IsAdminOrReadOnly]

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Grow serves the canonical reference dataset: no row has an owner, so no query is scoped by one.
        self.is_private_resource = False

    def get_owner(self, request: Request) -> None:
        return None

    # The kit's defaults inject the request owner as `user`; Grow rows have none, and no input may set one.
    def _get_validated_data(self, serializer: Serializer) -> dict[str, Any]:
        serializer.is_valid(raise_exception=True)
        return dict(serializer.validated_data)

    def _inject_user(self, data: dict[str, Any], request: Request) -> dict[str, Any]:
        return data

    def _get_manager_write_kwargs(self, request: Request) -> dict[str, Any]:
        # IsAdminOrReadOnly guarantees an admin `User` on every write reaching here.
        return {"actor": request.user}
