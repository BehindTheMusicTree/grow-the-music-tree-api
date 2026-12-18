from the_music_tree_api_kit.private_unique_resource.Fields import Fields as PrivateUniqueResourceFields


class Fields(PrivateUniqueResourceFields):
    NAME_PUBLIC = "name"
    NAME_INTERNAL = f"_{NAME_PUBLIC}"
    DESCENDANTS = "descendants"
    ROOT = "root"
    PARENT = "parent"
    TREE_NAME = "tree_name"
    CHILDREN = "children"
    SIDE = "side"
    IS_UNACCEPTED_ROOT = "is_unaccepted_root"
    IS_UMBRELLA = "is_umbrella"
    SCENE = "scene"
    SUMMARY = "summary"
    DESCRIPTION = "description"
    SUMMARY_SOURCE_URL = "summary_source_url"
    WIKIDATA_ID = "wikidata_id"
