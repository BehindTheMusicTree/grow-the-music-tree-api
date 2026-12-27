from types import SimpleNamespace
from typing import get_type_hints

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework import serializers

from tests.fixture_app.models import Criteria, Genre, Track
from the_music_tree_genre_kit.criteria.CriteriaSide import CriteriaSide
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType
from the_music_tree_genre_kit.serializer.model.criteria.output.detailed_tracks import (
    build_criteria_detailed_tracks_fields,
)
from the_music_tree_genre_kit.serializer.model.criteria.output.minimum import build_criteria_minimum_serializer
from the_music_tree_genre_kit.serializer.model.criteria.output.side import CriteriaSideSerializerMixin
from the_music_tree_genre_kit.serializer.model.criteria.output.simple import build_criteria_simple_serializer


@pytest.fixture
def criteria_tree(db):
    user = get_user_model().objects.create(username="fixture-user")
    criteria_type = CriteriaType.objects.create(label="genre")

    root = Criteria(user=user, type=criteria_type)
    root._name = "root"
    root.save()

    child = Criteria(user=user, type=criteria_type, parent=root)
    child._name = "child"
    child.save()

    return root, child


def test_criteria_minimum_serializer(criteria_tree):
    root, _child = criteria_tree

    serializer_class = build_criteria_minimum_serializer(Criteria)
    data = serializer_class(root).data

    assert data["uuid"] == str(root.uuid)
    assert data["name"] == "root"


def test_criteria_simple_serializer(criteria_tree):
    root, child = criteria_tree

    serializer_class = build_criteria_simple_serializer(Criteria)
    data = serializer_class(child).data

    assert data["uuid"] == str(child.uuid)
    assert data["name"] == "child"
    assert data["parent"]["uuid"] == str(root.uuid)
    assert data["parent"]["name"] == "root"


def test_criteria_simple_serializer_allows_a_null_parent_for_roots(criteria_tree):
    root, _child = criteria_tree

    serializer_class = build_criteria_simple_serializer(Criteria)

    assert serializer_class().fields["parent"].allow_null is True
    assert serializer_class(root).data["parent"] is None


def test_criteria_side_mixin_declares_the_criteria_side_enum():
    assert get_type_hints(CriteriaSideSerializerMixin.get_side)["return"] == CriteriaSide | None


def test_criteria_simple_serializer_resolves_side_from_genre_mti_subtype(db):
    user = get_user_model().objects.create(username="fixture-user")
    genre_type = CriteriaType.objects.create(label="genre")

    root = Genre(user=user, type=genre_type)
    root._name = "root"
    root.save()
    genre = Genre(user=user, type=genre_type, parent=root, side=CriteriaSide.POP, wikidata_id="Q9778")
    genre._name = "child"
    genre.save()

    serializer_class = build_criteria_simple_serializer(Criteria)
    data = serializer_class(genre.criteria_ptr).data

    assert data["side"] == CriteriaSide.POP
    assert data["wikidata_id"] == "Q9778"


def test_criteria_simple_serializer_side_is_none_for_non_genre_criteria(criteria_tree):
    root, _child = criteria_tree

    serializer_class = build_criteria_simple_serializer(Criteria)
    data = serializer_class(root).data

    assert data["side"] is None
    assert data["wikidata_id"] is None


def test_criteria_simple_serializer_summary_defaults_to_none(criteria_tree):
    root, _child = criteria_tree

    serializer_class = build_criteria_simple_serializer(Criteria)
    data = serializer_class(root).data

    assert data["summary"] is None


def test_criteria_simple_serializer_summary_round_trips_for_non_genre_criteria(criteria_tree):
    root, _child = criteria_tree
    root.summary = "A short blurb"
    root.save()

    serializer_class = build_criteria_simple_serializer(Criteria)
    data = serializer_class(root).data

    assert data["summary"] == "A short blurb"


def test_criteria_simple_serializer_summary_round_trips_for_genre(db):
    user = get_user_model().objects.create(username="fixture-user")
    genre_type = CriteriaType.objects.create(label="genre")

    genre = Genre(user=user, type=genre_type, summary="A short blurb")
    genre._name = "root"
    genre.save()

    serializer_class = build_criteria_simple_serializer(Criteria)
    data = serializer_class(genre.criteria_ptr).data

    assert data["summary"] == "A short blurb"


def test_build_criteria_detailed_tracks_fields(db):
    user = get_user_model().objects.create(username="fixture-user")
    track = Track.objects.create(user=user, title="Active")

    class TrackFixtureSerializer(serializers.ModelSerializer):
        class Meta:
            model = Track
            fields = ["uuid", "title"]

    tracks_fields = build_criteria_detailed_tracks_fields(TrackFixtureSerializer, "tracks", "tracks_count")

    class DetailedSerializer(serializers.Serializer):
        tracks = tracks_fields["tracks"]
        tracks_count = tracks_fields["tracks_count"]

    data = DetailedSerializer(SimpleNamespace(tracks=[track], tracks_count=1)).data

    assert data["tracks_count"] == 1
    assert [item["title"] for item in data["tracks"]] == ["Active"]


def _serialize_counting_queries(serializer_class, queryset):
    with CaptureQueriesContext(connection) as queries:
        serializer_class(serializer_class.setup_queryset(queryset), many=True).data
    return len(queries.captured_queries)


def _create_genres(user, genre_type, root, start, stop):
    for index in range(start, stop):
        genre = Genre(user=user, type=genre_type, parent=root, side=CriteriaSide.POP)
        genre._name = f"genre {index}"
        genre.save()


def test_criteria_simple_serializer_setup_queryset_keeps_query_count_constant(db):
    user = get_user_model().objects.create(username="fixture-user")
    genre_type = CriteriaType.objects.create(label="genre")
    root = Genre(user=user, type=genre_type)
    root._name = "root"
    root.save()
    serializer_class = build_criteria_simple_serializer(Criteria)
    queryset = Criteria.objects.filter(parent=root)

    _create_genres(user, genre_type, root, 0, 1)
    one = _serialize_counting_queries(serializer_class, queryset)
    _create_genres(user, genre_type, root, 1, 6)
    many = _serialize_counting_queries(serializer_class, queryset)

    assert many == one


def test_criteria_simple_serializer_setup_queryset_accepts_a_concrete_genre_queryset(db):
    user = get_user_model().objects.create(username="fixture-user")
    genre_type = CriteriaType.objects.create(label="genre")
    root = Genre(user=user, type=genre_type)
    root._name = "root"
    root.save()
    _create_genres(user, genre_type, root, 0, 2)
    serializer_class = build_criteria_simple_serializer(Criteria)

    data = serializer_class(serializer_class.setup_queryset(Genre._base_manager.filter(parent=root)), many=True).data

    assert [item["side"] for item in data] == [CriteriaSide.POP, CriteriaSide.POP]
