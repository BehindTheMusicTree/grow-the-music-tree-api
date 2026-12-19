import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_api_kit.exception.validation.FieldValidationErrorCode import FieldValidationErrorCode

from tests.fixture_app.models import Criteria, CriteriaPlaylist, Genre, Track, TrackPlaylistRel
from the_music_tree_genre_kit.criteria.CriteriaSide import CriteriaSide
from the_music_tree_genre_kit.criteria.playlist.bootstrap_criterialess_playlists_for_user import (
    bootstrap_criterialess_playlists_for_user,
)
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


@pytest.mark.django_db
def test_delete_instance_of_root_criteria_transfers_direct_tracks_and_clears_genre_and_reroots_children(
    user, genre_type, tag_type
):
    bootstrap_criterialess_playlists_for_user(user=user, criteria_playlist_model=CriteriaPlaylist)

    root_criteria = Criteria(user=user, type=genre_type)
    root_criteria._name = "root"
    root_criteria.save()

    child_criteria = Criteria(user=user, type=genre_type, parent=root_criteria)
    child_criteria._name = "child"
    child_criteria.save()

    CriteriaPlaylist.objects.create(user=user, type=genre_type, criteria=root_criteria)
    CriteriaPlaylist.objects.create(user=user, type=genre_type, criteria=child_criteria)

    genre_tagged_track = Track.objects.create(user=user, genre=root_criteria)
    direct_track = Track.objects.create(user=user)
    TrackPlaylistRel.objects.create(user=user, playlist=root_criteria.criteria_playlist, track=direct_track)

    Criteria.objects.delete_instance(root_criteria)

    genre_tagged_track.refresh_from_db()
    assert genre_tagged_track.genre is None

    genreless_playlist = CriteriaPlaylist.objects.get(user=user, criteria=None, type=genre_type)
    assert TrackPlaylistRel.objects.filter(playlist=genreless_playlist, track=direct_track).exists()

    child_playlist = CriteriaPlaylist.objects.get(criteria=child_criteria)
    assert child_playlist.is_root


@pytest.mark.django_db
def test_side_is_not_a_field_on_plain_criteria(user, tag_type):
    tag = Criteria(user=user, type=tag_type)
    tag._name = "some-tag"
    tag.save()

    assert not hasattr(tag, "side")
    assert not any(field.name == "side" for field in Criteria._meta.get_fields())


@pytest.mark.django_db
def test_save_with_duplicate_name_raises_app_validation_exception(user, genre_type):
    first = Criteria(user=user, type=genre_type)
    first._name = "Duplicate"
    first.save()

    second = Criteria(user=user, type=genre_type)
    second._name = "Duplicate"

    with pytest.raises(AppValidationException) as exc_info:
        second.save()
    assert exc_info.value.field_validation_error_code == FieldValidationErrorCode.NAME_DUPLICATE


@pytest.mark.django_db
def test_pop_side_on_non_root_child_raises(user, genre_type):
    root = Genre(user=user, type=genre_type)
    root._name = "root"
    root.save()

    child = Genre(user=user, type=genre_type, parent=root)
    child._name = "child"
    child.save()

    grandchild = Genre(user=user, type=genre_type, parent=child, side=CriteriaSide.POP)
    grandchild._name = "grandchild"

    with pytest.raises(AppValidationException):
        grandchild.save()


def _save_genre(user, genre_type, name, parent=None, side=None):
    genre = Genre(user=user, type=genre_type, parent=parent, side=side)
    genre._name = name
    genre.save()
    return genre


@pytest.mark.django_db
def test_second_pop_side_sibling_raises(user, genre_type):
    root = _save_genre(user, genre_type, "root")
    _save_genre(user, genre_type, "first-pop", parent=root, side=CriteriaSide.POP)

    with pytest.raises(AppValidationException) as exc_info:
        _save_genre(user, genre_type, "second-pop", parent=root, side=CriteriaSide.POP)

    assert exc_info.value.field_validation_error_code == FieldValidationErrorCode.REFERENCE_INVALID
    assert Genre.objects.filter(root=root, side=CriteriaSide.POP).count() == 1


@pytest.mark.django_db
def test_resaving_existing_pop_child_allowed(user, genre_type):
    root = _save_genre(user, genre_type, "root")
    pop_child = _save_genre(user, genre_type, "pop", parent=root, side=CriteriaSide.POP)

    Genre.objects.update_instance(pop_child, name="pop-renamed")

    assert Genre.objects.get(pk=pop_child.pk).side == CriteriaSide.POP


@pytest.mark.django_db
def test_new_pop_child_allowed_after_previous_moved_to_core(user, genre_type):
    root = _save_genre(user, genre_type, "root")
    old_pop_child = _save_genre(user, genre_type, "old-pop", parent=root, side=CriteriaSide.POP)
    Genre.objects.update_instance(old_pop_child, side=CriteriaSide.CORE)

    new_pop_child = _save_genre(user, genre_type, "new-pop", parent=root, side=CriteriaSide.POP)

    assert list(Genre.objects.filter(root=root, side=CriteriaSide.POP)) == [new_pop_child]


@pytest.mark.django_db
def test_reparent_query_count_is_independent_of_track_count(user, genre_type, tag_type):
    bootstrap_criterialess_playlists_for_user(user=user, criteria_playlist_model=CriteriaPlaylist)

    def count_reparent_queries(track_count):
        def genre(name, parent=None):
            criteria = Criteria(user=user, type=genre_type, parent=parent)
            criteria._name = name
            criteria.save()
            CriteriaPlaylist.objects.create(user=user, type=genre_type, criteria=criteria)
            return criteria

        root = genre(f"root{track_count}")
        old_parent = genre(f"old{track_count}", root)
        new_parent = genre(f"new{track_count}", root)
        moved = genre(f"moved{track_count}", old_parent)
        for _ in range(track_count):
            Track.objects.create(user=user, genre=moved)
        with CaptureQueriesContext(connection) as queries:
            Criteria.objects.update_instance(moved, parent=new_parent)
        return len(queries.captured_queries)

    assert count_reparent_queries(2) == count_reparent_queries(8)
