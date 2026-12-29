from typing import Any

from the_music_tree_api_kit.serializer.field.foreign_key.NonSelfReferencingField import NonSelfReferencingField


class CanonicalNonSelfReferencingField(NonSelfReferencingField):
    """`CanonicalDescendantAwareField` without the check on the `parent` column, which a genre does not use."""

    def get_scope_filters(self) -> dict[str, Any]:
        return {}
