import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection
from django.db.migrations.executor import MigrationExecutor
from rest_framework.test import APIClient

from tests.fixture_app.models import Criteria, CriteriaPlaylist, Track, TrackPlaylistRel
from tests.fixture_app.viewset import CriteriaPlaylistViewSet, TrackPlaylistRelSerializer
from the_music_tree_genre_kit.criteria.playlist.bootstrap_criterialess_playlists_for_user import (
    bootstrap_criterialess_playlists_for_user,
)
from the_music_tree_genre_kit.criteria.track_playlist_rel.tracks_count_annotation import tracks_count_annotation
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks
from the_music_tree_genre_kit.view.viewset.playlist.PlaylistTracksActionMixin import (
    PLAY_ORDERING,
    TRACK_ID_ORDERING,
)

APP = "the_music_tree_genre_kit"


@pytest.fixture
def user():
    return get_user_model().objects.create(username="fixture-user")


@pytest.fixture
def playlist(user):
    genre_type = CriteriaType.objects.create(pk=int(CriteriaTypePks.GENRE), label="genre")
    CriteriaType.objects.create(pk=int(CriteriaTypePks.TAG), label="tag")
    bootstrap_criterialess_playlists_for_user(user=user, criteria_playlist_model=CriteriaPlaylist)
    criteria = Criteria(user=user, type=genre_type)
    criteria._name = "House"
    criteria.save()
    return CriteriaPlaylist.objects.create(user=user, type=genre_type, criteria=criteria)


@pytest.mark.django_db
def test_duplicate_playlist_track_rel_is_rejected(user, playlist):
    track = Track.objects.create(user=user)
    TrackPlaylistRel.objects.create(user=user, playlist=playlist, track=track)

    with pytest.raises(IntegrityError):
        TrackPlaylistRel.objects.create(user=user, playlist=playlist, track=track)


@pytest.mark.django_db(transaction=True)
def test_migration_dedupes_and_renumbers_rels(user, playlist):
    first, second, unpositioned = (Track.objects.create(user=user) for _ in range(3))
    executor = MigrationExecutor(connection)
    # The data-only migration is irreversible; this disposable database has no graph data to restore.
    executor.recorder.record_unapplied(APP, "0024_restrict_regional_access")
    executor = MigrationExecutor(connection)
    executor.migrate([(APP, "0008_remove_track_archived")])
    old_rel = executor.loader.project_state([(APP, "0008_remove_track_archived")]).apps.get_model(
        APP, "TrackPlaylistRel"
    )
    for track_id, position in ((first.pk, 3), (first.pk, 7), (second.pk, 5), (unpositioned.pk, None)):
        old_rel.objects.create(user_id=user.pk, playlist_id=playlist.pk, track_id=track_id, position=position)

    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(executor.loader.graph.leaf_nodes())

    rels = TrackPlaylistRel.objects.filter(playlist=playlist).values_list("track_id", "position")
    assert sorted(rels, key=lambda rel: rel[1] or 0) == [(unpositioned.pk, None), (first.pk, 1), (second.pk, 2)]


@pytest.mark.django_db
def test_tracks_action_pages_rels_in_play_order(user, playlist):
    oldest, newest = Track.objects.create(user=user), Track.objects.create(user=user)
    TrackPlaylistRel.objects.create(user=user, playlist=playlist, track=oldest)
    TrackPlaylistRel.objects.create(user=user, playlist=playlist, track=newest)
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.get(f"/criteria-playlists/{playlist.uuid}/tracks/", {"page_size": 1})

    assert response.status_code == 200
    assert response.data["overallTotal"] == 2
    assert response.data["results"] == [{"position": 1, "track": str(newest.uuid)}]


@pytest.fixture
def ordered_tracks(user, playlist):
    """Three tracks in play order; the last one is unpositioned (sorts after positioned rels)."""
    tracks = [Track.objects.create(user=user) for _ in range(3)]
    for track in tracks:
        TrackPlaylistRel.objects.create(user=user, playlist=playlist, track=track)
    for track, position in zip(tracks, (1, 2, None), strict=True):
        TrackPlaylistRel.objects.filter(playlist=playlist, track=track).update(position=position)
    return tracks


def _get_tracks(user, playlist, **params):
    client = APIClient()
    client.force_authenticate(user=user)
    return client.get(f"/criteria-playlists/{playlist.uuid}/tracks/", params)


@pytest.mark.django_db
@pytest.mark.parametrize("start", [0, 1, 2])
def test_tracks_action_from_starts_at_track(user, playlist, ordered_tracks, start):
    response = _get_tracks(user, playlist, **{"from": str(ordered_tracks[start].uuid)})

    assert response.status_code == 200
    assert [rel["track"] for rel in response.data["results"]] == [str(t.uuid) for t in ordered_tracks[start:]]


@pytest.mark.django_db
def test_tracks_action_from_absent_track_is_404(user, playlist, ordered_tracks):
    outsider = Track.objects.create(user=user)

    assert _get_tracks(user, playlist, **{"from": str(outsider.uuid)}).status_code == 404


@pytest.mark.django_db
def test_tracks_action_from_malformed_uuid_is_400(user, playlist, ordered_tracks):
    assert _get_tracks(user, playlist, **{"from": "not-a-uuid"}).status_code == 400


@pytest.mark.django_db
def test_tracks_action_from_paginates(user, playlist, ordered_tracks):
    first_page = _get_tracks(user, playlist, page_size=1, **{"from": str(ordered_tracks[1].uuid)})
    second_page = _get_tracks(user, playlist, page_size=1, page=2, **{"from": str(ordered_tracks[1].uuid)})

    assert first_page.data["overallTotal"] == 2
    assert first_page.data["results"] == [{"position": 2, "track": str(ordered_tracks[1].uuid)}]
    assert second_page.data["results"] == [{"position": None, "track": str(ordered_tracks[2].uuid)}]


@pytest.mark.django_db
def test_tracks_count_annotation_counts_rels(user, playlist):
    TrackPlaylistRel.objects.create(user=user, playlist=playlist, track=Track.objects.create(user=user))

    annotated = CriteriaPlaylist.objects.annotate(n=tracks_count_annotation()).get(pk=playlist.pk)

    assert annotated.n == 1


@pytest.mark.django_db
def test_consumer_filters_before_pagination_and_anchor(user, playlist, ordered_tracks, monkeypatch):
    original = CriteriaPlaylistViewSet.get_track_playlist_rel_queryset
    monkeypatch.setattr(
        CriteriaPlaylistViewSet,
        "get_track_playlist_rel_queryset",
        lambda self, playlist: original(self, playlist).exclude(track=ordered_tracks[0]),
    )
    response = _get_tracks(user, playlist, page_size=1)
    assert response.data["overallTotal"] == 2
    assert response.data["results"][0]["track"] == str(ordered_tracks[1].uuid)
    assert _get_tracks(user, playlist, **{"from": str(ordered_tracks[0].uuid)}).status_code == 404


@pytest.mark.django_db
def test_tracks_serializer_receives_request_context(user, playlist, ordered_tracks, monkeypatch):
    original = TrackPlaylistRelSerializer.to_representation
    contexts = []

    def represent(self, instance):
        contexts.append(self.context)
        return original(self, instance)

    monkeypatch.setattr(TrackPlaylistRelSerializer, "to_representation", represent)
    assert _get_tracks(user, playlist).status_code == 200
    assert contexts and all(context["request"].user == user for context in contexts)


@pytest.mark.django_db
def test_genre_is_nullable_and_stored_on_rel(user, playlist):
    track = Track.objects.create(user=user)
    rel = TrackPlaylistRel.objects.create(user=user, playlist=playlist, track=track)
    assert rel.genre_id is None

    rel.genre = playlist.criteria
    rel.save()
    assert TrackPlaylistRel.objects.filter(playlist=playlist, genre=playlist.criteria).count() == 1


@pytest.fixture
def mixed_order_tracks(user, playlist):
    """Tracks in membership order (track pk, a random UUID, so sorted here); play order is tracks[2], tracks[0], tracks[1]."""
    tracks = sorted((Track.objects.create(user=user) for _ in range(3)), key=lambda track: track.pk)
    for track in tracks:
        TrackPlaylistRel.objects.create(user=user, playlist=playlist, track=track)
    for track, position in zip(tracks, (2, None, 1), strict=True):
        TrackPlaylistRel.objects.filter(playlist=playlist, track=track).update(position=position)
    return tracks


@pytest.fixture
def membership_ordering(monkeypatch):
    monkeypatch.setattr(
        CriteriaPlaylistViewSet,
        "get_track_playlist_rel_ordering",
        lambda self, playlist: TRACK_ID_ORDERING,
    )


def _listed_tracks(response):
    return [rel["track"] for rel in response.data["results"]]


@pytest.mark.django_db
def test_tracks_action_defaults_to_play_order(user, playlist, mixed_order_tracks):
    response = _get_tracks(user, playlist)
    assert _listed_tracks(response) == [str(mixed_order_tracks[i].uuid) for i in (2, 0, 1)]


@pytest.mark.django_db
def test_tracks_action_membership_ordering_lists_by_track_id(user, playlist, mixed_order_tracks, membership_ordering):
    response = _get_tracks(user, playlist)
    assert _listed_tracks(response) == [str(track.uuid) for track in mixed_order_tracks]
    assert [rel["position"] for rel in response.data["results"]] == [2, None, 1]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("ordering", "param", "anchor", "expected"),
    [
        (PLAY_ORDERING, "from", 0, [0, 1]),
        (PLAY_ORDERING, "from", 2, [2, 0, 1]),
        (PLAY_ORDERING, "after", 2, [0, 1]),
        (PLAY_ORDERING, "after", 0, [1]),
        (PLAY_ORDERING, "after", 1, []),
        (TRACK_ID_ORDERING, "from", 1, [1, 2]),
        (TRACK_ID_ORDERING, "after", 1, [2]),
        (TRACK_ID_ORDERING, "after", 2, []),
    ],
)
def test_tracks_action_from_and_after_follow_ordering(
    user, playlist, mixed_order_tracks, monkeypatch, ordering, param, anchor, expected
):
    monkeypatch.setattr(CriteriaPlaylistViewSet, "get_track_playlist_rel_ordering", lambda self, playlist: ordering)
    response = _get_tracks(user, playlist, **{param: str(mixed_order_tracks[anchor].uuid)})
    assert response.status_code == 200
    assert _listed_tracks(response) == [str(mixed_order_tracks[i].uuid) for i in expected]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("ordering", "expected"),
    [(PLAY_ORDERING, [2, 0, 1]), (TRACK_ID_ORDERING, [0, 1, 2])],
)
def test_tracks_action_after_walk_returns_each_member_once(
    user, playlist, mixed_order_tracks, monkeypatch, ordering, expected
):
    monkeypatch.setattr(CriteriaPlaylistViewSet, "get_track_playlist_rel_ordering", lambda self, playlist: ordering)
    walked, params = [], {"page_size": 1}
    while results := _listed_tracks(_get_tracks(user, playlist, **params)):
        walked.extend(results)
        params = {"page_size": 1, "after": results[-1]}
    assert walked == [str(mixed_order_tracks[i].uuid) for i in expected]


@pytest.mark.django_db
def test_tracks_action_after_absent_track_is_404(user, playlist, mixed_order_tracks):
    outsider = Track.objects.create(user=user)
    assert _get_tracks(user, playlist, after=str(outsider.uuid)).status_code == 404


@pytest.mark.django_db
def test_tracks_action_after_malformed_uuid_is_400(user, playlist, mixed_order_tracks):
    assert _get_tracks(user, playlist, after="not-a-uuid").status_code == 400


@pytest.mark.django_db
def test_tracks_action_from_and_after_cannot_be_combined(user, playlist, mixed_order_tracks):
    response = _get_tracks(
        user, playlist, **{"from": str(mixed_order_tracks[0].uuid), "after": str(mixed_order_tracks[1].uuid)}
    )
    assert response.status_code == 400
