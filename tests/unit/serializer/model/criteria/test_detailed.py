from the_music_tree_genre_kit.criteria.CriteriaSide import CriteriaSide

from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.Criteria import Criteria
from grow.serializer.model.criteria.output.detailed import CriteriaDetailedSerializer
from tests.utils.AppTestCase import AppTestCase
from tests.utils.essential_songs import add_essential_song
from tests.utils.song_graph import install_graph_from_parents


class TestCase(AppTestCase):
    def test_serializes_side(self):
        root = self.model_fixture_factory.create_genre("Electronic")
        child = self.model_fixture_factory.create_genre("Pop Electronic", parent=root)
        install_graph_from_parents()
        Genre.objects.filter(pk=child.pk).update(side=CriteriaSide.POP)
        child.refresh_from_db()

        data = CriteriaDetailedSerializer(child).data

        assert data["side"] == CriteriaSide.POP

    def test_serializes_side_as_none_by_default(self):
        root = self.model_fixture_factory.create_genre("Rock")

        data = CriteriaDetailedSerializer(root).data

        assert data["side"] is None

    def test_serializes_side_from_base_criteria_instance(self):
        root = self.model_fixture_factory.create_genre("Electronic")
        child = self.model_fixture_factory.create_genre("Pop Electronic", parent=root)
        install_graph_from_parents()
        Genre.objects.filter(pk=child.pk).update(side=CriteriaSide.POP)
        child.refresh_from_db()
        base_instance = Criteria.objects.get(uuid=child.uuid)

        data = CriteriaDetailedSerializer(base_instance).data

        assert data["side"] == CriteriaSide.POP

    def test_serializes_side_as_none_for_tag_from_base_criteria_instance(self):
        tag = self.model_fixture_factory.create_tag("Live")
        base_instance = Criteria.objects.get(uuid=tag.uuid)

        data = CriteriaDetailedSerializer(base_instance).data

        assert data["side"] is None

    def test_serializes_summary_as_none_by_default(self):
        tag = self.model_fixture_factory.create_tag("Live")

        data = CriteriaDetailedSerializer(tag).data

        assert data["summary"] is None

    def test_serializes_summary_for_tag(self):
        tag = self.model_fixture_factory.create_tag("Live", summary="Performed in front of an audience")

        data = CriteriaDetailedSerializer(tag).data

        assert data["summary"] == "Performed in front of an audience"

    def test_serializes_summary_for_genre_from_base_criteria_instance(self):
        genre = self.model_fixture_factory.create_genre("Electronic", summary="Music made with electronic instruments")
        base_instance = Criteria.objects.get(uuid=genre.uuid)

        data = CriteriaDetailedSerializer(base_instance).data

        assert data["summary"] == "Music made with electronic instruments"

    def test_serializes_essential_songs(self):
        genre = self.model_fixture_factory.create_genre("Electronic")
        track = self.model_fixture_factory.create_song("Strobe", genre=genre)
        add_essential_song(genre, track)

        data = CriteriaDetailedSerializer(genre).data

        assert [essential_song["uuid"] for essential_song in data["essential_songs"]] == [str(track.uuid)]

    def test_serializes_essential_songs_as_empty_list_by_default(self):
        genre = self.model_fixture_factory.create_genre("Rock")

        data = CriteriaDetailedSerializer(genre).data

        assert data["essential_songs"] == []

    def test_serializes_essential_songs_as_empty_list_for_tag_from_base_criteria_instance(self):
        tag = self.model_fixture_factory.create_tag("Live")
        base_instance = Criteria.objects.get(uuid=tag.uuid)

        data = CriteriaDetailedSerializer(base_instance).data

        assert data["essential_songs"] == []

    def test_serializes_wikidata_id_of_a_genre(self):
        genre = self.model_fixture_factory.create_genre("Electronic", wikidata_id="Q9778")
        base_instance = Criteria.objects.get(uuid=genre.uuid)

        data = CriteriaDetailedSerializer(base_instance).data

        assert data["wikidata_id"] == "Q9778"

    def test_serializes_wikidata_id_as_none_for_tag(self):
        tag = self.model_fixture_factory.create_tag("Live")

        data = CriteriaDetailedSerializer(tag).data

        assert data["wikidata_id"] is None

    def test_serializes_root_wikidata_id_as_none_for_tag(self):
        tag = self.model_fixture_factory.create_tag("Live")

        data = CriteriaDetailedSerializer(tag).data

        assert data["root"]["wikidata_id"] is None
