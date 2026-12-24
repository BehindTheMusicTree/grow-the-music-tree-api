from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel
from the_music_tree_genre_kit.genre_graph.models import GenreGraphNode

from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from tests.integration.criteria.GenreTestCase import GenreTestCase
from tests.utils.essential_songs import add_essential_song
from tests.utils.song_graph import install_graph_from_parents, install_song_graph, link_extra_parents


class TestCriteriaDetail(GenreTestCase):
    def test_detail_queries_and_fields(self):
        root = self.model_fixture_factory.create_genre("Root")
        small = self.model_fixture_factory.create_genre("Small", parent=root)
        parent = self.model_fixture_factory.create_genre("Parent", parent=root)
        large = self.model_fixture_factory.create_genre("Large", parent=parent)
        self.model_fixture_factory.create_genre("Small child", parent=small)
        for index in range(4):
            child = self.model_fixture_factory.create_genre(f"Child {index}", parent=large)
            self.model_fixture_factory.create_genre(f"Grandchild {index}", parent=child)
        for genre, count in ((small, 1), (large, 4)):
            for index in range(count):
                song = self.model_fixture_factory.create_song(f"{genre.name} {index}", genre=genre)
                song.artists.add(self.model_fixture_factory.create_artist(f"{genre.name} artist {index}"))
                add_essential_song(genre, song)

        install_graph_from_parents()

        def get(genre):
            return self.api_client.get(reverse("genre-detail", kwargs={"pk": genre.uuid}))

        with CaptureQueriesContext(connection) as small_queries:
            small_response = get(small)
        with CaptureQueriesContext(connection) as large_queries:
            response = get(large)
        assert small_response.status_code == response.status_code == 200
        assert len(small_queries) == len(large_queries)
        body = response.json()
        assert "tracks" not in body and "descendants" not in body
        assert body["tracksCount"] == 4
        assert {rel["ascendant"]["name"] for rel in body["ascendants"]} == {"Root", "Parent"}
        assert {child["name"] for child in body["children"]} == {f"Child {index}" for index in range(4)}
        assert len(body["essentialSongs"]) == 4

    def test_detail_lineage_reads_graph_parents_beyond_the_display_tree(self):
        # Gascony: the folk genre's display parent is Occitan folk, the overview is only a graph parent.
        france = self.model_fixture_factory.create_genre("France")
        occitan = self.model_fixture_factory.create_genre("Occitan folk", parent=france)
        overview = self.model_fixture_factory.create_genre("Gascony", parent=france)
        folk = self.model_fixture_factory.create_genre("Gascon folk", parent=occitan)
        install_song_graph(
            {france: [], occitan: [], overview: [], folk: []},
            classifications=[(occitan, france), (overview, france), (folk, occitan), (folk, overview)],
        )

        def get(genre):
            response = self.api_client.get(reverse("genre-detail", kwargs={"pk": genre.uuid}))
            assert response.status_code == 200
            return response.json()

        with CaptureQueriesContext(connection) as chain_queries:
            chain = get(overview)
        with CaptureQueriesContext(connection) as diamond_queries:
            detail = get(folk)
        assert len(chain_queries) == len(diamond_queries)
        for queries in (chain_queries, diamond_queries):
            assert sum("WITH RECURSIVE up" in query["sql"] for query in queries) == 1
        assert [child["name"] for child in chain["children"]] == ["Gascon folk"]
        assert chain["ancestorEdges"] == [{"parentUuid": str(france.uuid), "childUuid": str(overview.uuid)}]
        assert detail["parent"]["uuid"] == str(occitan.uuid)
        assert [(rel["ascendant"]["name"], rel["degree"]) for rel in detail["ascendants"]] == [
            ("Gascony", 1),
            ("Occitan folk", 1),
            ("France", 2),
        ]
        edges = [(edge["parentUuid"], edge["childUuid"]) for edge in detail["ancestorEdges"]]
        assert len(edges) == 4
        assert set(edges) == {
            (str(france.uuid), str(occitan.uuid)),
            (str(france.uuid), str(overview.uuid)),
            (str(occitan.uuid), str(folk.uuid)),
            (str(overview.uuid), str(folk.uuid)),
        }
        assert get(france)["ancestorEdges"] == []

    def test_detail_children_include_display_children_unknown_to_the_graph(self):
        parent = self.model_fixture_factory.create_genre("Parent")
        install_song_graph({parent: []})
        self.model_fixture_factory.create_genre("Created since the import", parent=parent)

        response = self.api_client.get(reverse("genre-detail", kwargs={"pk": parent.uuid}))

        assert [child["name"] for child in response.json()["children"]] == ["Created since the import"]

    def test_detail_flags_overviews_on_the_genre_its_parent_and_children(self):
        france = self.model_fixture_factory.create_genre("Music of France", tree_name="regional")
        brittany = self.model_fixture_factory.create_genre("Music of Brittany", parent=france, tree_name="regional")
        chanson = self.model_fixture_factory.create_genre("Chanson", parent=france, tree_name="regional")
        breton = self.model_fixture_factory.create_genre("Breton folk", parent=brittany, tree_name="regional")
        install_song_graph(
            {france: [], brittany: [], chanson: [], breton: []},
            classifications=[(brittany, france)],
            node_overrides={france: {"isOverview": True}, brittany: {"isOverview": True}},
            regional={chanson: france, breton: brittany},
        )
        since_import = self.model_fixture_factory.create_genre(
            "Created since the import", parent=france, tree_name="regional"
        )

        def get(genre):
            response = self.api_client.get(reverse("genre-detail", kwargs={"pk": genre.uuid}))
            assert response.status_code == 200
            return response.json()

        overview = get(france)
        assert overview["isOverview"] is True
        assert {child["name"]: child["isOverview"] for child in overview["children"]} == {
            "Music of Brittany": True,
            "Chanson": False,
            "Created since the import": False,
        }
        with CaptureQueriesContext(connection) as queries:
            genre = get(breton)
        node_table = f'FROM "{GenreGraphNode._meta.db_table}"'
        assert not [query["sql"] for query in queries if node_table in query["sql"]], "graph_node loaded lazily"
        assert genre["isOverview"] is False
        assert get(since_import)["isOverview"] is False
        assert genre["parent"] == {"uuid": str(brittany.uuid), "name": "Music of Brittany", "isOverview": True}
        assert get(chanson)["parent"]["isOverview"] is True

    def test_detail_regions_of_own_inherited_global_and_overview_genres(self):
        france = self.model_fixture_factory.create_genre("Music of France", tree_name="regional")
        chanson = self.model_fixture_factory.create_genre("Chanson", parent=france, tree_name="regional")
        realiste = self.model_fixture_factory.create_genre("Chanson realiste", parent=chanson, tree_name="regional")
        rock = self.model_fixture_factory.create_genre("Rock")
        install_song_graph(
            {france: [], chanson: [], realiste: [], rock: []},
            classifications=[(realiste, chanson)],
            node_overrides={france: {"isOverview": True}},
            regional={chanson: france},
        )

        def regions(genre):
            response = self.api_client.get(reverse("genre-detail", kwargs={"pk": genre.uuid}))
            assert response.status_code == 200
            return response.json()["regions"]

        region = {"uuid": str(france.uuid), "name": "Music of France"}
        assert regions(chanson) == [{**region, "isInherited": False}]
        assert regions(realiste) == [{**region, "isInherited": True}]
        assert regions(rock) == []
        assert regions(france) == []

    def test_detail_regions_are_sorted_by_name_then_uuid(self):
        france = self.model_fixture_factory.create_genre("Music of France", tree_name="regional")
        brittany = self.model_fixture_factory.create_genre("Music of Brittany", tree_name="regional")
        realiste = self.model_fixture_factory.create_genre("Chanson realiste", tree_name="regional")
        install_song_graph(
            {france: [], brittany: [], realiste: []},
            relations=[(realiste, france, "classification"), (realiste, brittany, "classification")],
            node_overrides={france: {"isOverview": True}, brittany: {"isOverview": True}},
        )

        regions = self.api_client.get(reverse("genre-detail", kwargs={"pk": realiste.uuid})).json()["regions"]

        assert [(region["name"], region["isInherited"]) for region in regions] == [
            ("Music of Brittany", False),
            ("Music of France", False),
        ]
        assert sorted(regions, key=lambda region: (region["name"], region["uuid"])) == regions

    def test_detail_lineage_of_a_genre_unknown_to_the_graph_is_its_display_parent(self):
        parent = self.model_fixture_factory.create_genre("Parent")
        other = self.model_fixture_factory.create_genre("Other")
        install_song_graph({parent: [], other: []})
        created = self.model_fixture_factory.create_genre(
            "Created since the import", parent=parent, tree_name="regional"
        )

        detail = self.api_client.get(reverse("genre-detail", kwargs={"pk": created.uuid})).json()
        other_detail = self.api_client.get(reverse("genre-detail", kwargs={"pk": other.uuid})).json()

        assert [(rel["ascendant"]["name"], rel["degree"]) for rel in detail["ascendants"]] == [("Parent", 1)]
        assert {(edge["parentUuid"], edge["childUuid"]) for edge in detail["ancestorEdges"]} == {
            (str(parent.uuid), str(created.uuid)),
        }
        assert other_detail["children"] == []

    def test_catalogue_pair_includes_primary_descendants(self):
        parent = self.model_fixture_factory.create_genre("Parent")
        child = self.model_fixture_factory.create_genre("Child", parent=parent)
        self.model_fixture_factory.create_song("Direct", genre=parent, youtube_video_id=None)
        self.model_fixture_factory.create_song("Child song", genre=child)

        install_graph_from_parents()
        response = self.api_client.get(reverse("genre-detail", kwargs={"pk": parent.uuid}))

        assert response.status_code == 200
        assert response.json()["catalogue"] == {
            "genreOnlyTracksCount": 1,
            "genreAndSubgenresTracksCount": {"global": 2, "regional": 1, "all": 2},
        }
        assert response.json()["tracksCount"] == 2

    def test_playlist_summary_counts_actual_members_by_scope(self):
        parent = self.model_fixture_factory.create_genre("Parent")
        child = self.model_fixture_factory.create_genre("Child", parent=parent)
        regional = self.model_fixture_factory.create_genre("Regional", tree_name="regional")
        link_extra_parents(regional, parent)
        direct = self.model_fixture_factory.create_song("Direct", genre=parent)
        child_song = self.model_fixture_factory.create_song("Child song", genre=child)
        regional_song = self.model_fixture_factory.create_song("Regional song", genre=regional)
        install_graph_from_parents()
        # Edit the playlist after the install, which publishes every song's playlist rels.
        playlist = GenrePlaylist.objects.get(criteria=parent)
        TrackPlaylistRel.objects.filter(playlist=playlist, track=child_song).delete()
        TrackPlaylistRel.objects.get_or_create(playlist=playlist, track=regional_song, defaults={"user": None})

        response = self.api_client.get(reverse("genre-detail", kwargs={"pk": parent.uuid}))

        assert response.status_code == 200
        summary = response.json()["criteriaPlaylist"]
        assert summary["uuid"] == str(playlist.uuid)
        assert summary["genreOnlyTracksCount"] == 1
        assert summary["genreAndSubgenresTracksCount"] == {"global": 1, "regional": 2, "all": 2}
        assert TrackPlaylistRel.objects.filter(playlist=playlist, track=direct).exists()

    def test_child_only_catalogue_matches_tree(self):
        parent = self.model_fixture_factory.create_genre("Parent")
        child = self.model_fixture_factory.create_genre("Child", parent=parent)
        self.model_fixture_factory.create_song("Child song", genre=child, youtube_video_id=None)

        install_graph_from_parents()
        detail = self.api_client.get(reverse("genre-detail", kwargs={"pk": parent.uuid})).json()
        tree = self.api_client.get(reverse("genre-playlist-list") + "tree/", {"tree_name": "global"}).json()
        tree_parent = next(row for row in tree if row["name"] == "Parent")
        assert (
            detail["catalogue"]
            == tree_parent["catalogue"]
            == {
                "genreOnlyTracksCount": 0,
                "genreAndSubgenresTracksCount": {"global": 1, "regional": 0, "all": 1},
            }
        )

    def test_catalogue_tree_includes_descendants_from_another_tree(self):
        parent = self.model_fixture_factory.create_genre("Canonical")
        regional = self.model_fixture_factory.create_genre("Regional", tree_name="regional")
        link_extra_parents(regional, parent)
        self.model_fixture_factory.create_song("Song", genre=regional)

        install_graph_from_parents()
        detail = self.api_client.get(reverse("genre-detail", kwargs={"pk": parent.uuid})).json()
        tree = self.api_client.get(reverse("genre-playlist-list") + "tree/", {"tree_name": "global"}).json()
        tree_parent = next(row for row in tree if row["name"] == "Canonical")
        assert (
            detail["catalogue"]
            == tree_parent["catalogue"]
            == {
                "genreOnlyTracksCount": 0,
                "genreAndSubgenresTracksCount": {"global": 0, "regional": 1, "all": 1},
            }
        )

    def test_scoped_catalogue_includes_direct_and_regional_descendants(self):
        parent = self.model_fixture_factory.create_genre("Canonical parent")
        child = self.model_fixture_factory.create_genre("Canonical child", parent=parent)
        regional = self.model_fixture_factory.create_genre("Regional child", tree_name="regional")
        link_extra_parents(regional, child)
        regional_child = self.model_fixture_factory.create_genre(
            "Regional grandchild", parent=regional, tree_name="regional"
        )
        for genre in (parent, child, regional, regional_child):
            self.model_fixture_factory.create_song(f"Song {genre.name}", genre=genre)

        install_graph_from_parents()
        parent_counts = self.api_client.get(reverse("genre-detail", kwargs={"pk": parent.uuid})).json()["catalogue"]
        regional_counts = self.api_client.get(reverse("genre-detail", kwargs={"pk": regional.uuid})).json()["catalogue"]
        tree = self.api_client.get(reverse("genre-playlist-list") + "tree/", {"tree_name": "global"}).json()
        assert parent_counts == next(row for row in tree if row["name"] == parent.name)["catalogue"]
        assert parent_counts == {
            "genreOnlyTracksCount": 1,
            "genreAndSubgenresTracksCount": {"global": 2, "regional": 3, "all": 4},
        }
        assert regional_counts == {"genreOnlyTracksCount": 1, "genreAndSubgenresTracksCount": {"all": 2}}

    def test_tag_detail(self):
        root = self.model_fixture_factory.create_tag("Mood")
        middle = self.model_fixture_factory.create_tag("Energy", parent=root)
        tag = self.model_fixture_factory.create_tag("Live", parent=middle)
        response = self.api_client.get(reverse("tag-detail", kwargs={"pk": tag.uuid}))
        assert response.status_code == 200
        assert "catalogue" not in response.json()
        assert response.json()["essentialSongs"] == []
        assert response.json()["tracksCount"] == 0
        assert "tracks" not in response.json() and "descendants" not in response.json()
        assert [
            (rel["ascendant"]["uuid"], rel["ascendant"]["name"], rel["degree"]) for rel in response.json()["ascendants"]
        ] == [
            (str(middle.uuid), "Energy", 1),
            (str(root.uuid), "Mood", 2),
        ]

    def test_update_and_exclude_queries_do_not_depend_on_song_count(self):
        small = self.model_fixture_factory.create_genre("Small")
        large = self.model_fixture_factory.create_genre("Large")
        for genre, count in ((small, 1), (large, 4)):
            for index in range(count):
                song = self.model_fixture_factory.create_song(f"{genre.name} {index}", genre=genre)
                song.artists.add(self.model_fixture_factory.create_artist(f"{genre.name} artist {index}"))
                add_essential_song(genre, song)
        with CaptureQueriesContext(connection) as small_queries:
            small_response = self._put_genre(small.uuid, {"summary": "Updated"})
        with CaptureQueriesContext(connection) as large_queries:
            large_response = self._put_genre(large.uuid, {"summary": "Updated"})
        assert small_response.status_code == large_response.status_code == 200
        assert len(small_queries) == len(large_queries)
        with CaptureQueriesContext(connection) as small_queries:
            small_response = self._post_genre_exclude(small.uuid)
        with CaptureQueriesContext(connection) as large_queries:
            large_response = self._post_genre_exclude(large.uuid)
        assert small_response.status_code == large_response.status_code == 200
        assert len(small_queries) == len(large_queries)
