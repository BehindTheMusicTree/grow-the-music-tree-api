import pytest
from django.contrib.auth import get_user_model
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_api_kit.exception.validation.FieldValidationErrorCode import FieldValidationErrorCode

from tests.fixture_app.models import Criteria
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks


@pytest.fixture
def user():
    return get_user_model().objects.create(username="fixture-user")


@pytest.fixture
def genre_type():
    return CriteriaType.objects.create(pk=int(CriteriaTypePks.GENRE), label="genre")


@pytest.fixture
def tag_type():
    return CriteriaType.objects.create(pk=int(CriteriaTypePks.TAG), label="tag")


@pytest.fixture
def make(user, genre_type, tag_type):
    def make(name, parent=None, criteria_type=genre_type, **kwargs):
        criteria = Criteria.objects.create(user=user, _name=name, parent=parent, **kwargs)
        if criteria.type_id != criteria_type.pk:
            criteria.type = criteria_type
            criteria.save(update_fields=["type"])
        return criteria

    return make


def error_code(callable_):
    with pytest.raises(AppValidationException) as exc_info:
        callable_()
    return exc_info.value.field_validation_error_code


@pytest.mark.django_db
def test_primary_ascendants_are_ordered_by_degree(make):
    rock = make("Rock")
    fusion = make("Fusion", parent=rock)
    nu = make("Nu", parent=fusion)

    assert set(nu.primary_ascendants()) == {fusion.pk, rock.pk}
    assert [degree for _ascendant, degree in nu.primary_ascendants().values()] == [1, 2]


@pytest.mark.django_db
def test_reparenting_updates_the_root_and_the_ascendants(make):
    rock, jazz = make("Rock"), make("Jazz")
    fusion = make("Fusion", parent=rock)

    Criteria.objects.update_instance(fusion, parent=jazz)

    fusion.refresh_from_db()
    assert fusion.root_id == jazz.pk
    assert set(fusion.primary_ascendants()) == {jazz.pk}


@pytest.mark.django_db
def test_parent_invariants_are_enforced(make, tag_type):
    rock = make("Rock")
    fusion = make("Fusion", parent=rock)
    mood = make("Mood", criteria_type=tag_type)

    assert error_code(lambda: make("Cross", parent=mood)) == FieldValidationErrorCode.REFERENCE_INVALID
    assert (
        error_code(lambda: Criteria.objects.update_instance(rock, parent=rock))
        == FieldValidationErrorCode.SELF_REFERENCE
    )
    rock.refresh_from_db()  # the failed update left its in-memory parent behind
    assert (
        error_code(lambda: Criteria.objects.update_instance(rock, parent=fusion))
        == FieldValidationErrorCode.ANCESTOR_REFERENCE
    )


@pytest.mark.django_db
def test_deleting_a_parent_reparents_its_children_to_the_nearest_survivor(make):
    rock = make("Rock")
    fusion = make("Fusion", parent=rock)
    nu = make("Nu", parent=fusion)

    Criteria.objects.delete_instance(fusion)

    nu.refresh_from_db()
    assert nu.parent == rock and nu.root == rock
