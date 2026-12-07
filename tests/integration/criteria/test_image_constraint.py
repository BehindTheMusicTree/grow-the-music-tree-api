from django.db import IntegrityError, transaction

from grow.model.criteria.children.genre.Genre import Genre
from tests.integration.criteria.GenreTestCase import GenreTestCase


class TestCase(GenreTestCase):
    def test_database_refuses_a_partial_image(self):
        genre = self.model_fixture_factory.create_genre("EDM")

        with self.assertRaises(IntegrityError), transaction.atomic():
            Genre.objects.filter(pk=genre.pk).update(image_url="https://upload.wikimedia.org/edm.jpg")
