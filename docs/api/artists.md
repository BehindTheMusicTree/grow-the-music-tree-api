# Artists

## Overview

Reference artists with their MusicBrainz details, group memberships, links and release-group albums.

## Base Path

`/v1/artists/`

Reads are public. The import endpoints take the `X-API-Key` header (`PIPELINE_API_KEY`) or an admin token.

## Endpoints

#### List

`GET {base}`

`{uuid, name, albums, tracksCount, createdOn}` per artist, `albums` being `{uuid, name, albumArtists}`.

#### Retrieve

`GET {base}{uuid}/`

```json
{
  "uuid": "…",
  "name": "Radiohead",
  "musicbrainzArtistId": "a74b1b7f-71a5-4011-9441-d0b5e4122711",
  "type": "group",
  "country": "GB",
  "beginYear": 1985,
  "endYear": null,
  "ended": false,
  "origin": {"name": "Abingdon", "kind": "city", "source": "begin_area", "wikidataId": "Q1111", "longitude": -1.28, "latitude": 51.67, "regionId": "Q21"},
  "places": [{"relationship": "formation", "source": "wikidata", "name": "Abingdon", "kind": "city", "wikidataId": "Q1111", "longitude": -1.28, "latitude": 51.67, "regionId": "Q21"}],
  "links": [{"kind": "official", "url": "https://radiohead.com"}],
  "members": [{"artist": {"uuid": "…", "name": "Thom Yorke"}, "beginYear": 1985, "endYear": null, "ended": false, "roles": ["vocals"]}],
  "memberOf": [],
  "albums": [{"uuid": "…", "name": "OK Computer", "year": "1997", "primaryType": "Album", "secondaryTypes": []}],
  "tracksCount": 42,
  "playableTracksCount": 13,
  "createdOn": "…",
  "updatedOn": "…"
}
```

`type`: `person|group|orchestra|choir|character|other|null`. `links[].kind`:
`official|wikipedia|wikidata|spotify|youtube|bandcamp|soundcloud|discogs|social`. `memberOf` has the `members` shape,
`artist` being the group. Links are ordered by kind then URL, memberships by `beginYear`, albums by `year` (a four-digit string) then name.
`origin` is the place of origin, `null` when MusicBrainz has none: `source` is `begin_area` (born / formed there) or `area`
(the artist's area, used when there is no begin area). `kind` is the MusicBrainz area type, lowercased (`country`,
`subdivision`, `city`…), `null` when the area has no type. `wikidataId`, `longitude`/`latitude` and `regionId` (the region map's id, for `/map?region=`)
are each `null` when unknown. `regionId` is also `null` when the latest region map does not draw that region, so `/map?region=` always resolves.
`origin` is deprecated in favour of `places` and will be removed (#1086).

`places` lists every place of the artist, `[]` when there is none, keeping all sources even when they disagree. `source`
is `musicbrainz` (`relationship` `birth`, `formation`, `begin` or `base`) or `wikidata` (`birth`, `formation` or `work`).
`name` (always set for `musicbrainz`), `kind`, `wikidataId` (always set for `wikidata`), `longitude`/`latitude` and
`regionId` may be `null`; `regionId` follows the same rule as `origin`. Places are ordered by `source`, `relationship`,
`wikidataId`, then the MusicBrainz area id, which is not served.
`tracksCount` includes all of the artist's songs, including songs without a genre. `playableTracksCount` counts songs with a YouTube video and no stored unplayable reason. It is independent of the viewer's country, so it can exceed the viewer-filtered `library/songs/?artist=<uuid>&playable=true` total when regional restrictions apply.

#### Genre counts

`GET {base}{uuid}/genre-counts/`

Public. Sparse per-genre counts of the artist's canonical songs, for pruning the genre tree to the artist's footprint:

```json
[{"genre": "…", "songsCount": 12, "catalogue": {
  "genreOnlyTracksCount": 3,
  "genreAndSubgenresTracksCount": {"global": 10, "regional": 2, "all": 12}
}}]
```

Only non-zero nodes are listed: every genre whose primary subtree holds at least one of the artist's songs, ancestors
included. `songsCount` is all of the artist's songs in the subtree (what `library/songs/?genre=<uuid>&artist=<uuid>`
lists); `catalogue` breaks the artist's catalogue songs down by coverage scope. `genre` is `null` for the artist's
songs without a genre. An artist without songs gives `[]`; 404 for an unknown artist.

An artist's songs: `GET /v1/library/songs/?artist=<uuid>&ordering=title|-title|albumYear|-albumYear`
(nulls last). `albumYear` uses the song's `first_release_year` where the pipelines supply one, falling back to a
four-digit album year; songs with neither sort with the nulls.

`GET /v1/library/songs/?playable=true|false`: playable means `youtube_video_id` is set and
`youtube_unplayable_reason` is empty.
`?from=<song uuid>` starts the list at that song (included) in the current ordering (nulls last, ties by id). Without
`ordering`, cursor pages (no `page`) sort by id, or by title with `artist`; numbered pages sort by `created_on`, or by
id with `with_total=false`. 404 if the song is not in the filtered list, 400 if not a UUID. See
[pagination modes](songs.md#pagination-modes).

`isSpecialPurpose` (read-only boolean, also on nested artists) is true for the special-purpose MBIDs (Various Artists,
Unknown, etc.).

#### Search

`GET {base}search/?q=<text>&limit=<n>`

Public typeahead over artist names and MusicBrainz aliases, accent- and case-insensitive and typo-tolerant. `q` is 2-100
characters and `limit` defaults to 10 (max 25); otherwise 400. Special-purpose artists are excluded. Not paginated.

`{uuid, name, disambiguation, type, country, beginYear, endYear, matchedAlias, recordingCount}` per artist, best match
first:

1. exact name;
2. name starting with `q` as a whole word (followed by a space or ASCII punctuation up to `/`);
3. name starting with `q` otherwise;
4. name or alias similar to `q`, the closest first.

Artists of equal match are ordered by `recordingCount`. `matchedAlias` is set only for a similar match where an alias
matched better than the name, so it is null for every name starting with `q`. A query too broad to answer within 3 s
returns 503 `query_timeout`. Throttled to 120 requests per minute per client.

#### Import

Staged like the songs import, run by the nightly pipeline **after** the songs import (so song artists already carry
their MBID):

1. `POST {base}import-runs/` → `{runId}`
2. `PUT {base}import-runs/<runId>/parts/<n>/` per gzip NDJSON part, one artist per line:
   `{musicbrainz_artist_id, name, type, country, begin_year, end_year, ended, origin: {name, kind (nullable), source, wikidata_id, longitude, latitude, region_id} | null (optional), places: [{relationship, source, name, musicbrainz_area_id, kind, wikidata_id, longitude, latitude, region_id}] (optional; a repeated place, same source, relationship and area or Wikidata id, is refused), members: [{musicbrainz_artist_id, begin_year, end_year, ended, roles}], links: [{kind, url}], release_groups: [{musicbrainz_release_group_id, title, primary_type, secondary_types, first_release_year}]}`
3. `POST {base}import-runs/<runId>/commit/` → `{taskId}`
4. `GET {base}import/<taskId>/status/`: polling also re-enqueues a merge lost to a worker restart (it stays `pending` until the re-run finishes)

Creating a run abandons any uncommitted artists run. The merge upserts artists on MBID, replaces their memberships
(members missing from the database are skipped), places, links and release-group album credits, and deletes artists missing
from the run that no track or hand-made album credits. An empty run is rejected.

**Delta runs.** `POST {base}import-runs/` with `{"mode": "delta"}` (default `full`) makes the run carry only changed
artists. Deleted artists are listed in a gzip NDJSON body of `{musicbrainz_artist_id}` lines sent with
`PUT {base}import-runs/<runId>/deletions/` before the commit. The merge upserts the run's artists and deletes only the
listed ones (same credit guards); nothing else is deleted, and a run with no artists is accepted.
