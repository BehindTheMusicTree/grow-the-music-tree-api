from typing import Any

from the_music_tree_genre_kit.serializer.field.foreign_key.DescendantAwareField import DescendantAwareField


class CanonicalDescendantAwareField(DescendantAwareField):
    """Reference to a canonical row: Grow rows have no owner column, so the lookup is not scoped by one."""

    def get_scope_filters(self) -> dict[str, Any]:
        return {}
