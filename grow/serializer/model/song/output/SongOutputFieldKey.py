from enum import StrEnum


class SongOutputFieldKey(StrEnum):
    CREATED_ON = "created_on"
    UPDATED_ON = "updated_on"
    UUID = "uuid"
    RELATIVE_URL = "relative_url"
    TITLE = "title"
    ARTISTS = "artists"
    ALBUM = "album"
    TRACK_NUMBER = "track_number"
    GENRE = "genre"
    RATING = "rating"
    LANGUAGE = "language"
    PLAYLISTS_PUBLIC = "playlists"
    PLAY_COUNT = "play_count"
    YOUTUBE_VIDEO = "youtube_video"
    MUSICBRAINZ_RECORDING_ID = "musicbrainz_recording_id"
    FIRST_RELEASE_YEAR = "first_release_year"
    ESSENTIAL_GENRES = "essential_genres"
