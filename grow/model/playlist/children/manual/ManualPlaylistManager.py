from the_music_tree_api_kit.public_standard_resource.StandardResourceManager import StandardResourceManager

from .Fields import Fields


class ManualPlaylistManager(StandardResourceManager):
    def get_default_ordering(self) -> list[str]:
        return [Fields.NAME_INTERNAL]
