from grow.model.criteria.children.tag.Tag import Tag
from grow.view.viewset.model.criteria.CriteriaViewSet import CriteriaViewSet


class TagViewSet(CriteriaViewSet):
    # The removed `tags/tree/` route must not reach the detail lookup, which would answer 400 for a non-UUID pk.
    lookup_value_regex = r"(?!tree(?:[/.]|$))[^/.]+"

    def __init__(self, **kwargs):
        super().__init__(model_class=Tag, **kwargs)
