from django.contrib.auth.models import User
from django.db import IntegrityError, connection, transaction

from grow.model.song.Song import Song
from tests.utils.AppTestCase import AppTestCase

TABLES = (
    "grow_album",
    "grow_artist",
    "grow_criteria",
    "grow_curation_entry",
    "grow_genre_edge_rule",
    "grow_history_entry",
    "grow_play",
    "the_music_tree_genre_kit_track",
    "the_music_tree_genre_kit_playlist",
    "the_music_tree_genre_kit_track_playlist_rel",
)


class TestCase(AppTestCase):
    def test_every_catalogue_table_has_validated_owner_check(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT conname, convalidated FROM pg_constraint WHERE conname = ANY(%s)",
                [[f"{table}_no_catalogue_owner" for table in TABLES]],
            )
            rows = dict(cursor.fetchall())

        assert set(rows) == {f"{table}_no_catalogue_owner" for table in TABLES}
        assert all(rows.values())

    def test_owned_song_row_is_rejected(self):
        song = self.model_fixture_factory.create_song("Owned", self.model_fixture_factory.create_genre("Rock"))
        owner = User.objects.create(username="someone")

        with self.assertRaises(IntegrityError), transaction.atomic():
            Song.objects.filter(pk=song.pk).update(user=owner)
