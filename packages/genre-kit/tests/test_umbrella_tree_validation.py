"""An umbrella needs a child, except a current overview, which groups the sub-genres of a place that exists today."""

import pytest
from rest_framework.exceptions import ValidationError

from the_music_tree_genre_kit.serializer.model.criteria.input.tree_import.schema import load_genre_tree_schema
from the_music_tree_genre_kit.serializer.model.criteria.input.tree_import.serializer import (
    CriteriaTreeImportSerializer,
)


def _validate(tree: list) -> list:
    serializer = CriteriaTreeImportSerializer(data={"tree_name": "regional", "tree": tree})
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data["tree"]


def _umbrella(**extra) -> dict:
    return {"id": "Q1", "name": "Brittany", "is_umbrella": True, "children": [], **extra}


def test_current_umbrella_without_child_is_accepted():
    assert _validate([_umbrella(overview_type="current")])


@pytest.mark.parametrize("extra", [{"overview_type": "historical"}, {}])
def test_umbrella_without_child_is_rejected(extra):
    with pytest.raises(ValidationError):
        _validate([_umbrella(**extra)])


def test_umbrella_with_nested_child_is_accepted():
    assert _validate([_umbrella(children=[{"id": "Q2", "name": "Child"}])])


def test_unknown_overview_type_is_rejected():
    with pytest.raises(ValidationError):
        _validate([_umbrella(overview_type="medieval")])


def test_schema_accepts_umbrella_without_child_and_declares_overview_type():
    node = load_genre_tree_schema()["$defs"]["node"]

    assert node["properties"]["overviewType"]["enum"] == ["current", "historical"]
    assert "if" not in node
