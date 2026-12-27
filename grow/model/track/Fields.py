from the_music_tree_genre_kit.track.Fields import Fields as TrackFields


class Fields(TrackFields):
    # Criteria -> Genre (MTI child accessor), the path the serializers prefetch from a criteria root.
    GENRE = "genre"
    SONG_RELATED_NAME = "song"
    ESSENTIAL_FOR_GENRES_RELATED_NAME = "essential_genres"
