import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import FieldError
from django.db.models import F, OrderBy, Q
from rest_framework.exceptions import NotAuthenticated
from rest_framework.test import APIRequestFactory

from tests.fixture_app.models import FixtureCategory, FixtureItem
from the_music_tree_api_kit.base.BaseManager import BaseManager
from the_music_tree_api_kit.base.BaseQuerySet import get_related_model
from the_music_tree_api_kit.view.permission.IsAuthenticatedReturn401 import IsAuthenticatedReturn401


@pytest.fixture
def user(db):
    return get_user_model().objects.create(username="manager-user")


@pytest.fixture
def category(user):
    return FixtureCategory.objects.create(name="Rock", user=user)


@pytest.fixture
def item(user, category):
    return FixtureItem.objects.create(name="Song", category=category, user=user)


def test_bare_base_manager_requires_overrides():
    manager = BaseManager()
    with pytest.raises(NotImplementedError):
        manager.get_default_ordering()
    with pytest.raises(NotImplementedError):
        manager.delete_instance(object())


@pytest.mark.django_db
def test_get_or_create_creates_then_finds(user):
    created, was_created = FixtureCategory.objects.get_or_create(name="Jazz", user=user)
    assert was_created is True
    found, was_created = FixtureCategory.objects.get_or_create(name="Jazz", user=user)
    assert was_created is False
    assert found.pk == created.pk


@pytest.mark.django_db
def test_get_or_create_applies_defaults_only_on_create(user, category):
    other = FixtureCategory.objects.create(name="Other", user=user)
    item, created = FixtureItem.objects.get_or_create(name="Track", user=user, defaults={"category": category})
    assert created is True
    assert item.category_id == category.pk
    again, created = FixtureItem.objects.get_or_create(name="Track", user=user, defaults={"category": other})
    assert created is False
    assert again.category_id == category.pk


@pytest.mark.django_db
def test_update_instance_regular_field_uses_public_name(item):
    updated = FixtureItem.objects.update_instance(item, _name="Renamed")
    assert updated._name == "Renamed"
    item.refresh_from_db()
    assert item._name == "Renamed"


@pytest.mark.django_db
def test_update_instance_many_to_many_and_save_kwargs(user, item, category):
    other = FixtureCategory.objects.create(name="Other", user=user)
    FixtureItem.objects.update_instance(item, related_categories=[category, other], using="default")
    assert set(item.related_categories.values_list("pk", flat=True)) == {category.pk, other.pk}


@pytest.mark.django_db
def test_update_instance_unknown_field_raises(item):
    with pytest.raises(ValueError, match="does not exist"):
        FixtureItem.objects.update_instance(item, nope=1)


@pytest.mark.django_db
def test_transform_field_key_leaves_other_keys(item):
    assert FixtureItem.objects._transform_field_key(item, "name") == "_name"
    assert FixtureItem.objects._transform_field_key(item, "category") == "category"


def test_get_related_model_paths():
    assert get_related_model(FixtureItem, "category") is FixtureCategory
    assert get_related_model(FixtureItem, "category__icontains") is FixtureCategory
    assert get_related_model(FixtureItem, "icontains") is FixtureItem
    assert get_related_model(FixtureItem, "nope") is FixtureItem
    assert get_related_model(FixtureItem, "category__nope") is FixtureCategory


@pytest.mark.django_db
def test_filter_with_invalid_related_path_raises_field_error():
    with pytest.raises(FieldError):
        list(FixtureItem.objects.filter(nope__name="x"))


@pytest.mark.django_db
def test_filter_transforms_name_in_kwargs_and_related(item):
    assert FixtureItem.objects.filter(name="Song").count() == 1
    assert FixtureItem.objects.filter(category__name="Rock").count() == 1
    assert FixtureItem.objects.filter(name__icontains="son").count() == 1


@pytest.mark.django_db
def test_filter_with_nested_and_negated_q(item):
    q = Q(name="Song") & ~Q(category__name="Nope") & (Q(name="x") | Q(name__icontains="so"))
    assert FixtureItem.objects.filter(q).count() == 1
    assert FixtureItem.objects.filter(~Q(name="Song")).count() == 0


@pytest.mark.django_db
def test_exclude_get_create_via_queryset(user, category, item):
    assert FixtureItem.objects.exclude(name="Song").count() == 0
    assert FixtureItem.objects.exclude(Q(name="Song")).count() == 0
    assert FixtureItem.objects.get(name="Song").pk == item.pk
    qs = FixtureItem.objects.all()
    created = qs.create(name="Another", category=category, user=user)
    assert created._name == "Another"
    same, was_created = qs.get_or_create(name="Another", user=user, category=category)
    assert was_created is False
    assert same.pk == created.pk


@pytest.mark.django_db
def test_order_by_variants(user, category):
    FixtureItem.objects.create(name="B", category=category, user=user)
    FixtureItem.objects.create(name="A", category=category, user=user)
    qs = FixtureItem.objects.all()

    assert [i._name for i in qs.order_by("name")] == ["A", "B"]
    assert [i._name for i in qs.order_by("-name")] == ["B", "A"]
    assert [i._name for i in qs.order_by(OrderBy(F("name")))] == ["A", "B"]
    assert [i._name for i in qs.order_by(OrderBy(F("name"), descending=True))] == ["B", "A"]
    assert len(qs.order_by(OrderBy(F("category__name")))) == 2
    assert len(qs.order_by("-category__name")) == 2
    assert len(qs.order_by(OrderBy(F("created_on"), descending=True))) == 2
    assert len(qs.order_by("-created_on")) == 2


def _request(user):
    request = APIRequestFactory().get("/")
    request.user = user
    return request


def test_is_authenticated_return_401_allows_authenticated():
    user = get_user_model()(username="u")
    assert IsAuthenticatedReturn401().has_permission(_request(user), None) is True


def test_is_authenticated_return_401_raises_for_anonymous():
    with pytest.raises(NotAuthenticated) as exc_info:
        IsAuthenticatedReturn401().has_permission(_request(AnonymousUser()), None)
    assert exc_info.value.detail["code"] == "authentication_required"


@pytest.mark.django_db
def test_uuid_model_sets_uuid_when_adding(user):
    instance = FixtureCategory(_name="Fresh", user=user)
    instance.pk = None
    instance._set_uuid_if_necessary()
    assert instance.pk is not None
    assert instance.uuid == instance.pk


@pytest.mark.django_db
def test_uuid_model_keeps_existing_pk(category):
    pk = category.pk
    category._state.adding = False
    category._set_uuid_if_necessary()
    assert category.pk == pk
