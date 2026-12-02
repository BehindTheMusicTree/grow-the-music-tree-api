from the_music_tree_api_kit.commons_image.helpers import commons_image_representation

from grow.serializer.schema.common import CommonsImageRepresentationSerializer
from tests.utils.AppTestCase import AppTestCase


class TestCase(AppTestCase):
    def test_serializer_declares_exactly_the_keys_of_the_representation(self):
        artist = self.model_fixture_factory.create_artist("A")
        artist.image_url = "https://upload.wikimedia.org/a.jpg"
        artist.image_page_url = "https://commons.wikimedia.org/a"
        artist.image_license = "CC BY"

        representation = commons_image_representation(artist)

        assert representation is not None
        assert set(representation) == set(CommonsImageRepresentationSerializer().fields)
