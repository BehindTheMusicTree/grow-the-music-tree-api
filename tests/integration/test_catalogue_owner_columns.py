from django.db import connection

from tests.utils.AppTestCase import AppTestCase

# Catalogue tables have no owner column; the kit tables keep theirs.
DROPPED_OWNER_TABLES = (
    "grow_album",
    "grow_artist",
    "grow_criteria",
    "grow_curation_entry",
    "grow_genre_edge_rule",
    "grow_history_entry",
    "grow_play",
    "grow_bulk_import_run",
    "grow_import_attempt",
)
KIT_TABLES = (
    "the_music_tree_genre_kit_track",
    "the_music_tree_genre_kit_playlist",
    "the_music_tree_genre_kit_track_playlist_rel",
)
CONSTRAINTS = {f"{table}_no_catalogue_owner": True for table in KIT_TABLES}


def _constraints() -> dict[str, bool]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT conname, convalidated FROM pg_constraint WHERE conname LIKE '%%_no_catalogue_owner'")
        return dict(cursor.fetchall())


def _tables_with_owner_column(tables: tuple[str, ...]) -> list[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT table_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND column_name = 'user_id' AND table_name = ANY(%s) "
            "ORDER BY table_name",
            [list(tables)],
        )
        return [row[0] for row in cursor.fetchall()]


class CatalogueOwnerColumnTestCase(AppTestCase):
    def test_kit_constraints_stay_validated_at_head(self):
        assert _constraints() == CONSTRAINTS

    def test_catalogue_tables_no_longer_have_an_owner_column(self):
        assert _tables_with_owner_column(DROPPED_OWNER_TABLES) == []

    def test_kit_tables_keep_their_owner_column(self):
        assert _tables_with_owner_column(KIT_TABLES) == sorted(KIT_TABLES)
