import pytest
from django.contrib.auth import get_user_model
from rest_framework.exceptions import ValidationError

from tests.fixture_app.models import Criteria, Track
from the_music_tree_genre_kit.criteria.selection.counts import CriteriaCoverageCounts
from the_music_tree_genre_kit.criteria.selection.coverage import (
    CriteriaCoverage,
    criteria_selection_predicate,
    parse_coverage,
)
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType


def make_criteria(user, kind, name, parent=None):
    criteria = Criteria(user=user, type=kind, _name=name, parent=parent)
    criteria.save()
    return criteria


def make_track(user, genre):
    track = Track(user=user, genre=genre)
    track.save()
    return track


@pytest.mark.parametrize("value", ["", "other", "genreOnly"])
def test_invalid_coverage(value):
    with pytest.raises(ValidationError):
        parse_coverage(value)


def test_coverage_defaults_and_requires_selection():
    assert parse_coverage(None, criteria_selected=False) == CriteriaCoverage.AND_DESCENDANTS
    assert parse_coverage("genre_only") == CriteriaCoverage.ONLY
    with pytest.raises(ValidationError):
        parse_coverage("genre_only", criteria_selected=False)


@pytest.mark.django_db
def test_selection_uses_parent_closure_and_preserves_population():
    user = get_user_model().objects.create(username="owner")
    other = get_user_model().objects.create(username="other")
    kind = CriteriaType.objects.create(label="genre")
    root = make_criteria(user, kind, "root")
    left = make_criteria(user, kind, "left", parent=root)
    right = make_criteria(user, kind, "right", parent=root)
    leaf = make_criteria(user, kind, "leaf", parent=left)
    unrelated = make_criteria(user, kind, "unrelated")
    own = make_track(user, root)
    child = make_track(user, leaf)
    genreless = make_track(user, None)
    make_track(other, leaf)
    scoped = Track.objects.filter(user=user)
    criteria = Criteria.objects.filter(user=user)

    def select(pk, coverage):
        return set(scoped.filter(criteria_selection_predicate(pk, coverage, criteria)).values_list("pk", flat=True))

    assert select(root.pk, CriteriaCoverage.ONLY) == {own.pk}
    assert select(root.pk, CriteriaCoverage.AND_DESCENDANTS) == {own.pk, child.pk}
    assert select(left.pk, CriteriaCoverage.AND_DESCENDANTS) == {child.pk}
    assert select(right.pk, CriteriaCoverage.AND_DESCENDANTS) == set()
    assert select(unrelated.pk, CriteriaCoverage.AND_DESCENDANTS) == set()
    restricted = criteria.exclude(pk=root.pk)
    for coverage in CriteriaCoverage:
        predicate = criteria_selection_predicate(root.pk, coverage, restricted)
        assert not scoped.filter(predicate).exists()
    assert select(None, CriteriaCoverage.ONLY) == {genreless.pk}
    assert select(None, CriteriaCoverage.AND_DESCENDANTS) == {genreless.pk}


@pytest.mark.parametrize("exact,inclusive", [(-1, 0), (2, 1), (True, 1), (0, None)])
def test_invalid_count_projection(exact, inclusive):
    with pytest.raises(ValueError, match="Coverage counts must be"):
        CriteriaCoverageCounts(exact, inclusive)
