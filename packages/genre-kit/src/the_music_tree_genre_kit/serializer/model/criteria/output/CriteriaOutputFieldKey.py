from enum import StrEnum


class CriteriaOutputFieldKey(StrEnum):
    CREATED_ON = "created_on"
    UPDATED_ON = "updated_on"
    UUID = "uuid"
    NAME = "name"
    NAME_INTERNAL = "_name"
    ROOT = "root"
    PARENT = "parent"
    DESCENDANTS = "descendants"
    CHILDREN = "children"
    SIDE = "side"
    WIKIDATA_ID = "wikidata_id"
    SUMMARY = "summary"
    TREE_NAME = "tree_name"
