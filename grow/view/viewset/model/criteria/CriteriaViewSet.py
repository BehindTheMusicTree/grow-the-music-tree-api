from django.db.models import prefetch_related_objects
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response
from the_music_tree_genre_kit.criteria.CriteriaTreeName import CriteriaTreeName
from the_music_tree_genre_kit.view.viewset.AbstractCriteriaViewSet import AbstractCriteriaViewSet

from grow.model.criteria.Criteria import Criteria
from grow.serializer.model.criteria.input.post import CriteriaPostSerializer
from grow.serializer.model.criteria.input.put import CriteriaPutSerializer
from grow.serializer.model.criteria.output.detailed import CriteriaDetailedSerializer
from grow.serializer.model.criteria.output.essential_songs import essential_song_rows_prefetch
from grow.serializer.model.criteria.output.overview import CriteriaOverviewSerializer
from grow.serializer.model.criteria.output.simple import CriteriaSimpleSerializer
from grow.serializer.schema.common import PAGE_PARAMETERS, paginated_serializer
from grow.serializer.schema.genre import GenreTreeNodeSerializer
from grow.view.viewset.GrowModelViewSet import GrowModelViewSet


@extend_schema_view(
    destroy=extend_schema(responses={status.HTTP_204_NO_CONTENT: None}),
    overview=extend_schema(responses=CriteriaOverviewSerializer),
    tree=extend_schema(
        parameters=[OpenApiParameter("tree_name", str, enum=list(CriteriaTreeName.values), required=True)],
        responses=GenreTreeNodeSerializer(many=True),
        description="Roots of the requested tree, each with its nested children.",
    ),
    import_tree=extend_schema(
        parameters=PAGE_PARAMETERS,
        responses={status.HTTP_201_CREATED: paginated_serializer("CriteriaTreeImportPage", CriteriaSimpleSerializer)},
    ),
)
class CriteriaViewSet(AbstractCriteriaViewSet[Criteria], GrowModelViewSet[Criteria]):
    def __init__(
        self,
        model_class: type[Criteria],
        create_serializer_class=CriteriaPostSerializer,
        update_serializer_class=CriteriaPutSerializer,
        simple_serializer_class=CriteriaSimpleSerializer,
        detailed_serializer_class=CriteriaDetailedSerializer,
        filterset_class=None,
        **kwargs,
    ):
        if filterset_class is None:
            # Filtersets must be imported after Django is loaded
            from the_music_tree_genre_kit.filtering.set.criteria.CriteriaFilterSet import CriteriaFilterSet

            filterset_class = CriteriaFilterSet

        super().__init__(
            model_class=model_class,
            filterset_class=filterset_class,
            simple_serializer_class=simple_serializer_class,
            detailed_serializer_class=detailed_serializer_class,
            create_serializer_class=create_serializer_class,
            update_serializer_class=update_serializer_class,
            **kwargs,
        )

    @action(detail=False, methods=["get"], pagination_class=None)
    def tree(self, request):
        # The kit's action answers a bare array; without this, the schema wraps it in a page.
        return super().tree(request)

    def create(self, request, *args, **kwargs):
        return self._handle_post(request)

    def destroy(self, request, *args, **kwargs):
        """
        Delete a criteria.

        When deleting a criteria:
        - If it has children and a parent, children are reassigned to the parent
        - If it has children but no parent, children become root criteria
        - If it's a root criteria, tracks are moved to the criterialess playlist
        - The criteria playlist is deleted along with the criteria
        """
        return self._handle_destroy()

    def list(self, *args, **kwargs):
        return self._handle_list()

    def retrieve(self, *args, **kwargs) -> Response:
        return self._handle_retrieve()

    def update(self, request, *args, **kwargs):
        return self._handle_update(request)

    @action(detail=True, methods=["get"])
    def overview(self, request: Request, *args, **kwargs) -> Response:
        instance = self.get_object()
        prefetch_related_objects([instance], essential_song_rows_prefetch("genre"))
        return Response(data=CriteriaOverviewSerializer(instance).data)
