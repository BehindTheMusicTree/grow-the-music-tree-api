from drf_spectacular.utils import extend_schema_field, extend_schema_serializer
from rest_framework import serializers
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks
from the_music_tree_genre_kit.serializer.model.criteria.output.simple import build_criteria_simple_serializer

from grow.genre_graph.models import ClassificationEdgeType
from grow.genre_graph.parents import ClassificationLinks, classification_links
from grow.genre_music.summary import LOADED_CONTEXT_KEY, context_links
from grow.model.criteria.Criteria import Criteria
from grow.serializer.model.criteria.output.classification import ClassificationParentSerializer
from grow.serializer.model.criteria.output.minimum import CriteriaMinimumSerializer

_KitCriteriaSimpleSerializer = build_criteria_simple_serializer(Criteria)


def join_genre(queryset, prefix=""):
    """Join the `Genre` subtype of the serialized rows, when they are base criteria."""
    model = queryset.model
    for name in filter(None, prefix.split("__")):
        model = model._meta.get_field(name).related_model
    if any(field.name == "genre" for field in model._meta.get_fields()):
        return queryset.select_related(f"{prefix}genre")
    return queryset


class GraphClassificationMixin(serializers.Serializer):
    """The genre's parents and root in the published graph, read once per batch of serialized siblings and shared
    through the request context (genre summaries fill the same key)."""

    classification_parents = serializers.SerializerMethodField()
    classification_root = serializers.SerializerMethodField()

    @extend_schema_field(ClassificationParentSerializer(many=True))
    def get_classification_parents(self, instance):
        if instance.type_id == int(CriteriaTypePks.TAG):
            # The graph holds genres only: a tag has its single tree parent.
            return [
                {**parent, "type": ClassificationEdgeType.CLASSIFICATION.value}
                for parent in self._tag_parents(instance)
            ]
        return self._links(instance).parents.get(instance.pk, [])

    @extend_schema_field(CriteriaMinimumSerializer(allow_null=True))
    def get_classification_root(self, instance):
        if instance.type_id == int(CriteriaTypePks.TAG):
            return None
        return self._links(instance).roots.get(instance.pk)

    def _tag_parents(self, instance) -> list[dict]:
        parent = instance.parent
        return [{"uuid": parent.pk, "name": parent.name}] if parent is not None else []

    def _shared_context(self) -> dict:
        # DRF hands out a new dict on each read of `context` when the serializer was built without one.
        root = self.root
        if not hasattr(root, "_context"):
            root._context = {}
        return root._context

    def _links(self, instance) -> ClassificationLinks:
        context = self._shared_context()
        links = context_links(context)
        loaded = context.setdefault(LOADED_CONTEXT_KEY, set())
        if instance.pk not in loaded:
            batch = {pk for pk in self._sibling_pks(instance) if pk not in loaded}
            links.update(classification_links(batch))
            loaded.update(batch)
        return links

    def _sibling_pks(self, instance) -> set:
        """The pks of the criteria serialized next to `instance`: its list, or the `source` of each row of the list
        that nests this serializer, so a page costs one query."""
        parent = self.parent
        items: list = [instance]
        if isinstance(parent, serializers.ListSerializer):
            if parent.instance is not None:
                items = parent.instance
            elif isinstance(getattr(parent.parent, "parent", None), serializers.ListSerializer):
                # A `many=True` field of a serializer that is itself serialized in a list (name conflict groups):
                # the rows come from the outer list, under this field's name.
                items = [
                    item
                    for row in parent.parent.parent.instance
                    for item in (
                        row.get(parent.field_name) if isinstance(row, dict) else getattr(row, parent.field_name)
                    )
                ]
        elif parent is not None and isinstance(parent.parent, serializers.ListSerializer):
            items = [getattr(row, self.source, None) for row in parent.parent.instance]
        return {item.pk for item in items if item is not None} | {instance.pk}


@extend_schema_serializer(deprecate_fields=["primary_parents"])
class CriteriaSimpleSerializer(GraphClassificationMixin, _KitCriteriaSimpleSerializer):  # type: ignore[valid-type,misc]
    """Serves tags, which keep the deprecated `primary_parents`, the classification parents without their type."""

    primary_parents = serializers.SerializerMethodField()
    tmt_id = serializers.CharField(read_only=True, allow_null=True)

    @extend_schema_field(CriteriaMinimumSerializer(many=True))
    def get_primary_parents(self, instance):
        if instance.type_id == int(CriteriaTypePks.TAG):
            return self._tag_parents(instance)
        return self._links(instance).primary_parents.get(instance.pk, [])

    @classmethod
    def setup_queryset(cls, queryset, prefix=""):
        # The kit also prefetches the legacy parent links, which this serializer no longer reads.
        return join_genre(queryset.select_related(f"{prefix}parent"), prefix)

    class Meta(_KitCriteriaSimpleSerializer.Meta):  # type: ignore[name-defined]
        fields = [
            *_KitCriteriaSimpleSerializer.Meta.fields,  # type: ignore[name-defined]
            "primary_parents",
            "classification_parents",
            "classification_root",
            "tmt_id",
        ]
