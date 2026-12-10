from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks
from the_music_tree_genre_kit.serializer.model.criteria.output.simple import build_criteria_simple_serializer

from grow.genre_graph.parents import classification_parents
from grow.genre_music.summary import LOADED_CONTEXT_KEY, PARENTS_CONTEXT_KEY
from grow.model.criteria.Criteria import Criteria
from grow.serializer.model.criteria.output.minimum import CriteriaMinimumSerializer

_KitCriteriaSimpleSerializer = build_criteria_simple_serializer(Criteria)


class GraphPrimaryParentsMixin(serializers.Serializer):
    """`primary_parents` are the genre's parents in the published graph, read once per batch of serialized siblings
    and shared through the request context (genre playlist summaries fill the same key)."""

    primary_parents = serializers.SerializerMethodField()

    @extend_schema_field(CriteriaMinimumSerializer(many=True))
    def get_primary_parents(self, instance):
        if instance.type_id == int(CriteriaTypePks.TAG):
            # The graph holds genres only: a tag has its single tree parent.
            parent = instance.parent
            return [{"uuid": parent.pk, "name": parent.name}] if parent is not None else []
        root = self.root
        if not hasattr(root, "_context"):
            root._context = {}
        parents = root._context.setdefault(PARENTS_CONTEXT_KEY, {})
        loaded = root._context.setdefault(LOADED_CONTEXT_KEY, set())
        if instance.pk not in loaded and instance.pk not in parents:
            batch = {pk for pk in self._sibling_pks(instance) if pk not in loaded}
            parents.update(classification_parents(batch))
            loaded.update(batch)
        return parents.get(instance.pk, [])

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


class CriteriaSimpleSerializer(GraphPrimaryParentsMixin, _KitCriteriaSimpleSerializer):  # type: ignore[valid-type,misc]
    tmt_id = serializers.CharField(read_only=True, allow_null=True)

    @classmethod
    def setup_queryset(cls, queryset, prefix=""):
        # The kit also prefetches the legacy parent links, which this serializer no longer reads.
        queryset = queryset.select_related(f"{prefix}parent")
        model = queryset.model
        for name in filter(None, prefix.split("__")):
            model = model._meta.get_field(name).related_model
        if any(field.name == "genre" for field in model._meta.get_fields()):
            return queryset.select_related(f"{prefix}genre")
        return queryset

    class Meta(_KitCriteriaSimpleSerializer.Meta):  # type: ignore[name-defined]
        fields = [*_KitCriteriaSimpleSerializer.Meta.fields, "primary_parents", "tmt_id"]  # type: ignore[name-defined]
