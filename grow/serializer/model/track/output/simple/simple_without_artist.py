from rest_framework import serializers
from the_music_tree_genre_kit.track.Track import Track

from grow.serializer.model.album.minimum import AlbumMinimumSerializer
from grow.serializer.model.criteria.output.minimum import CriteriaMinimumSerializer
from grow.serializer.model.track.output.TrackOutputFieldKey import TrackOutputFieldKey


class TrackSimpleWithoutPlaylistAndArtistSerializer(serializers.ModelSerializer):
    album = AlbumMinimumSerializer(allow_null=True)
    genre = CriteriaMinimumSerializer(source="song.membership_genre", allow_null=True)

    class Meta:
        model = Track
        fields = [
            TrackOutputFieldKey.UUID.value,
            TrackOutputFieldKey.TITLE.value,
            TrackOutputFieldKey.ALBUM.value,
            TrackOutputFieldKey.GENRE.value,
            TrackOutputFieldKey.RATING.value,
            TrackOutputFieldKey.LANGUAGE.value,
            TrackOutputFieldKey.PLAY_COUNT.value,
        ]
