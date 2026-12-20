from django.conf import settings
from rest_framework.serializers import ModelSerializer
from the_music_tree_api_kit.serializer.AppInputSerializer import AppInputSerializer

from grow.model.criteria.Criteria import Criteria
from grow.serializer.field.foreign_key.CanonicalDescendantAwareField import CanonicalDescendantAwareField
from grow.serializer.field.UniquePerUserNameField import UniquePerUserNameField

from .Fields import Fields


class CriteriaPostSerializer(ModelSerializer, AppInputSerializer):
    name = UniquePerUserNameField(
        max_length=settings.CRITERIA_NAME_LEN_MAX, allow_blank=False, required=True, model=Criteria
    )
    parent = CanonicalDescendantAwareField(  # type: ignore
        queryset=Criteria.objects.all(), required=False, allow_null=True
    )

    class Meta:
        model = Criteria
        fields = [Fields.NAME_PUBLIC, Fields.PARENT]
