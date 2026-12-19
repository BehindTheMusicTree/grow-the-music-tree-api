from tests.fixture_app.manager import TrackManager
from the_music_tree_genre_kit.checks import check_track_genre_field


def _error_ids():
    return [error.id for error in check_track_genre_field(None)]


def test_configured_genre_field_passes():
    assert _error_ids() == []


def test_missing_genre_field_is_e002(monkeypatch):
    monkeypatch.delattr(TrackManager, "genre_field")
    assert _error_ids() == ["the_music_tree_genre_kit.E002"]


def test_unknown_genre_field_name_is_e003(monkeypatch):
    monkeypatch.setattr(TrackManager, "genre_field", "missing")
    assert _error_ids() == ["the_music_tree_genre_kit.E003"]


def test_non_relation_genre_field_is_e004(monkeypatch):
    monkeypatch.setattr(TrackManager, "genre_field", "title")
    assert _error_ids() == ["the_music_tree_genre_kit.E004"]


def test_foreign_key_to_another_model_is_e004(monkeypatch):
    monkeypatch.setattr(TrackManager, "genre_field", "album")
    assert _error_ids() == ["the_music_tree_genre_kit.E004"]
