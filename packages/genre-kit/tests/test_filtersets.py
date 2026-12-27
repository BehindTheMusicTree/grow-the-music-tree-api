import pytest
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException

from tests.fixture_app.models import Criteria
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks
from the_music_tree_genre_kit.filtering.set.criteria.CriteriaFilterSet import CriteriaFilterSet


@pytest.fixture
def user(db):
    user = get_user_model().objects.create(username="fixture-user")
    CriteriaType.objects.create(pk=int(CriteriaTypePks.GENRE), label="genre")
    CriteriaType.objects.create(pk=int(CriteriaTypePks.TAG), label="tag")
    return user


def _criteria(user, name, parent=None):
    criteria = Criteria(user=user, type_id=int(CriteriaTypePks.GENRE), parent=parent)
    criteria._name = name
    criteria.save()
    return criteria


def _qs(filterset_class, queryset, data):
    return filterset_class(data=data, queryset=queryset, request=RequestFactory().get("/", data)).qs


def _names(filterset_class, queryset, **data):
    return {obj.name for obj in _qs(filterset_class, queryset, data)}


def test_criteria_filterset_name_and_parent(user):
    fiesta = _criteria(user, "Fiesta")
    _criteria(user, "Punk", parent=fiesta)
    _criteria(user, "Pop")

    assert _names(CriteriaFilterSet, Criteria.objects.all(), name="pu") == {"Punk"}
    assert _names(CriteriaFilterSet, Criteria.objects.all(), parent=str(fiesta.pk)) == {"Punk"}


def test_criteria_filterset_name_ranks_exact_then_prefix_then_contains(user):
    for name in ["Acid techno", "Techno kayō", "Ambient techno", "Techno", "Pop"]:
        _criteria(user, name)

    ranked = [c.name for c in _qs(CriteriaFilterSet, Criteria.objects.all(), {"name": "techno"})]

    assert ranked == ["Techno", "Techno kayō", "Acid techno", "Ambient techno"]


def test_criteria_filterset_rejects_blank_name(user):
    with pytest.raises(AppValidationException):
        _qs(CriteriaFilterSet, Criteria.objects.all(), {"name": ""})
