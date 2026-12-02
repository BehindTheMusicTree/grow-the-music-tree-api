import importlib
import pkgutil

import pytest
from django.core.exceptions import FieldDoesNotExist
from django.db.models import ForeignKey, OneToOneField
from rest_framework.serializers import BaseSerializer, ModelSerializer

import grow.serializer


def _all_serializers() -> list[type[ModelSerializer]]:
    for module in pkgutil.walk_packages(grow.serializer.__path__, "grow.serializer."):
        importlib.import_module(module.name)
    found: set[type[ModelSerializer]] = set()
    stack = [ModelSerializer]
    while stack:
        for sub in stack.pop().__subclasses__():
            if sub not in found:
                found.add(sub)
                stack.append(sub)
    return sorted((s for s in found if getattr(getattr(s, "Meta", None), "model", None)), key=lambda s: s.__qualname__)


def _nullable_relation_violations() -> list[str]:
    violations = []
    for serializer in _all_serializers():
        model = serializer.Meta.model
        for name, field in serializer._declared_fields.items():
            if not isinstance(field, BaseSerializer) or getattr(field, "many", False) or field.allow_null:
                continue
            source = field.source or name
            if "." in source:
                continue
            try:
                model_field = model._meta.get_field(source)
            except FieldDoesNotExist:
                continue
            if isinstance(model_field, ForeignKey | OneToOneField) and model_field.null:
                violations.append(f"{serializer.__module__}.{serializer.__qualname__}.{name}")
    return violations


def test_serializers_of_nullable_relations_allow_null():
    """A nested serializer over a null=True relation emits null, so its schema must say nullable."""
    assert _nullable_relation_violations() == []
