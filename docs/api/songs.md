# Songs

## Overview

Every canonical MusicBrainz song, with or without a genre or a playable video.

## Base Path

`/v1/library/songs/`

Reads are public. Writes take an admin token; the import endpoints take the `X-API-Key` header (`PIPELINE_API_KEY`)
or an admin token.

## Endpoints

#### Retrieve

`GET {base}{uuid}/`

The list fields plus `firstReleaseYear` (null when unknown) and `essentialGenres` (`[{uuid, name}]`). A `PATCH`
answers with the same shape.

#### Search

`GET {base}search/?q=<text>&limit=<n>&genre=any|with|without&playable=true|false`

Public typeahead over song titles and credited artist names. Authentication is ignored, so a stale token can't fail it.
Accents, case and punctuation are folded (`ac/dc` = `ac dc`, `Björk` = `bjork`), and every query word must match a
title or artist word as a prefix, in any order (`queen bohem`). Only the first 8 words count. A query with no letter or
digit returns `[]`.

- `q`: 2-100 characters.
- `limit`: 1-50, default 8.
- `genre`: `with` keeps songs with a genre, `without` keeps genreless ones (the songs an admin still has to link),
  `any` (default) keeps both.
- `playable`: `true` keeps songs with a playable video, `false` keeps the others. Omitted, it keeps both.

Anything else returns 400. Not paginated.

```json
[
  {
    "uuid": "…",
    "title": "Comfortably Numb",
    "artists": [{"uuid": "…", "name": "Pink Floyd", "isSpecialPurpose": false}],
    "genre": {"uuid": "…", "name": "Progressive rock"},
    "youtubeVideo": {"id": "…", "unplayableReason": null, "viewCount": 123456},
    "firstReleaseYear": 1979
  }
]
```

`genre` is null for a genreless song. Results come highest score first. The score is the song's static rank, capped
at 2000, plus a title bonus:

- 700 for a title equal to the query;
- 200 for a title starting with the query;
- none for any other match.

A much more popular song can therefore come before an obscure one with an exact title. Ties go to the higher title
bonus, then to the higher uncapped rank. In the static rank, having a genre weighs most, then a playable video, then
popularity: MusicBrainz recording count and YouTube views, each on a capped log scale (`grow/song_search/rank.py`).

A possessive `'s` or `’s` is dropped from the words to match, so `muse's` needs no separate word starting with `s`.
The exact and prefix title bonuses still compare the query as typed.

Responses are cached per query until the next song, artist or genre write. Throttled to 120 requests per minute per
client.

Error responses:

- 503 with `details.code: "search_unavailable"` until the projection has been built once
  (built automatically after the first import that finds it unbuilt; `manage.py rebuild_song_search` forces it).
- 503 with `details.code: "query_timeout"` when the query exceeds its 3 s statement timeout.

Search reads `grow_song_search`, a projection of the songs (title and artist words, genre and playable flags, rank).
The best ranked songs have their own small indexes, so a search reads their matches
without fetching the others.

Once built, the songs and artists merges keep it current in the same transaction, and so do the song and genre ORM writes.
While it is unbuilt, the merges skip it and queue one bulk build (`song-search-build` task) after they commit.
`manage.py rebuild_song_search` rebuilds it from scratch and swaps it in. Searches keep being served while it runs,
but song, artist and genre writes wait for it, imports included: run it outside the nightly pipeline window. `manage.py rebuild_song_search --check` prints the `missing`, `orphaned` and `stale` row counts and
fails if any of them is non-zero.

#### List by genre

`GET {base}?genre=<uuid>&coverage=genre_and_subgenres&subgenres=<scope>`

With inclusive coverage, contract 4 supports `restricted` (direct songs plus restricted descendants),
`extended` (direct songs plus all accessible descendants), and `expressions` (the additional descendants reached
by extended coverage). The exact `coverage=genre_only` selects only directly assigned songs and rejects `subgenres`.

For existing clients, `global` aliases `restricted`, `all` aliases `extended`, and `regional` selects
`expressions` plus direct songs. The default is `all`, so a global genre's list includes the songs of its
expressions unless `global` or `restricted` is asked for.
Regional genres only accept `all` among the legacy values. Contract 4 scopes work for either tree.

#### Genre selection

Use `GET /v1/genres/tree/` for the published tree. Its `nodes` and `edges` use genre UUIDs.
Each `edges` entry has a `type`: `classification` or `succession`. Each node has a `classificationRootId`:
the UUID of its unique declared root (including itself if declared), or `null` if there is no unique root or
that root is not in the response. `revision` identifies the published graph, not a cursor.
Each node also carries the genre's stored `side` (`core`, `pop` or `null`), `isUmbrella`, `wikidataId` (an item ID or
a `LOCAL:` identity, `null` when absent) and `viewsCount`: the genre's global weight, the summed YouTube views of its
playable songs, descendants included, unfiltered by artist, country or scope.

Use `GET /v1/library/songs/selection/?genre=<uuid>` to browse all catalogue songs in that selection, or add
`playable=true` for playback. `playable=false` selects songs that are not playable for the viewer. Results are songs,
and carry no position. The genre on a song is its active reference
attribution, not the genre used to start the selection. `genre=genreless` selects songs without any active reference
attribution and rejects explicit `coverage` or `subgenres`. The coverage scopes and defaults above apply to genre UUIDs.
A song reachable through two parents appears and counts once. An optional `artist=<uuid>` intersects the selection
with the artist's credited songs.

Use `GET /v1/genres/selection-counts/?genre=<uuid-or-genreless>` with the same scope and artist filters for
`{genreId, catalogueCount, playableCount}`. `genreId` is null for Genreless. Counts are for the whole selection before
an anchor or pagination. `GET /v1/genres/selection-counts/grouped/` accepts an optional `artist` and returns `results`
with the same counts for each active genre at its default scope, plus Genreless. The catalogue count is not restricted
by video availability. Playable songs require a video, no global unplayable reason, and a policy permitting playback
for the trusted viewer country. With no trusted country, an attempt is allowed unless the policy blocks everywhere
(e.g. an empty allowlist). Playback and count responses include `X-Playback-Country` and are `private, no-store`.

The selection action only supports forward cursor pagination and accepts `true` or `false` for boolean parameters.
Follow `next` with the same filters and country;
restart if the selection or graph revision changes. Its only `ordering` is `title`, which requires `artist`: any other
value, `title` without `artist` and a blank `artist=` return 400. Without `ordering`, pages sort by `uuid`, or by
`title` with `artist`. The `from`, `playable_first`, and `with_total` rules below apply.

#### Operating the shadow selection counts

Migration `0204` installs empty tables and statement triggers, not a catalogue backfill. `GET /v1/genres/selection-counts/` and `GET /v1/genres/selection-counts/grouped/`
without `artist` read these buckets: they return 503 with `details.code: "genre_selection_counts_unavailable"` until the
projection is built and ready, or while its definition fingerprint differs from the deployed code; it never returns zeros
or scans the catalogue. Grouped counts with `artist` read that artist's buckets (`grow_artist_selection_count`, migration `0206`) when those are
ready and current, and otherwise aggregate that artist's songs live; they never return 503. Rollback reverts the reader code
to the song-table aggregation and leaves the buckets and triggers intact. The counters store direct `grow` node IDs (including unbound nodes), not ancestors or
memberships. A missing attribution has its own NULL bucket. Known viewers use a default plus a signed
country adjustment; unknown viewers have a separate count. Never interpret an unbuilt projection as zero songs.

The Grow operator runs `manage.py rebuild_genre_selection_counts` with exactly one mode:

- `--measure` runs only the candidate SELECT, without the source gate or any writes. It reports compute time and
  temporary blocks, not the time to verify, publish and commit. Run off peak outside an import. Allow for the
  separate conservation scan, disk, WAL and worker drain limits; a timeout is not evidence that a window is safe.
- `--if-stale` builds if the singleton is missing, unready or has a different definition fingerprint. `--rebuild`
  forces replacement, including after drift. Both acquire the catalogue write gate (`--lock-timeout-ms`, default
  5000, bounds acquisition, **not** build time). They block catalogue writes until commit. Do not schedule either at
  deploy time. Obtain a maintenance window first; if it cannot be bounded safely, leave the projection unpublished
  pending online catch-up. Record total wall time as well as `gate_ms_before_commit`. Failure rolls back the build.
- `--check` independently compares all buckets with the playback predicate in one snapshot, including country
  exceptions. It reports the fingerprint, age and bounded samples, fails on drift or stale state and never repairs.
  Require a clean check after building, recovery or a rollback and before any future reader switch.

Once built, ordinary writes use transition tables under the existing source gate. Change only one contributing
source (song, track ownership, reference attribution) per SQL statement; use separate statements in one transaction.
Source `TRUNCATE` invalidates and clears the projection. Full song imports regenerate counts after stale deletion;
deltas replace contributions for uploaded and deleted IDs. Both restore readiness in the same transaction. Compare
`selection_counts` time and total merge wall time with comparable runs; investigate regressions over 10% before
cutover. Old writers still fire the database triggers. Keep the existing reader on any discrepancy; to suspend
maintenance, drain writers, take the catalogue source gate in a transaction and clear `grow_genre_selection_state`.
Rebuild and check before relying on counts again. Roll back application code before reversing migration `0204`.
Installation refuses busy writers; reversal also refuses busy readers. Drain conflicting work and retry the migration.

The artist buckets (`grow_artist_selection_count`, `grow_artist_selection_policy`, `grow_artist_selection_state`) follow
the same protocol with `manage.py rebuild_artist_selection_counts` (`--measure`, `--if-stale`, `--rebuild`, `--check`).
Song merges maintain them by capture and compare: a merge takes the state out of ready, records the buckets of the
affected tracks before its writes and applies the difference afterwards. A merge whose affected scope exceeds 2,000,000
tracks leaves the projection not ready and logs a warning; it is not rebuilt automatically, so the reader serves the
live aggregation until an operator runs `--if-stale` in a window and then `--check`. Deploy with
`rebuild_artist_selection_counts --if-stale` in a maintenance window; without it the artist path stays on songs.

#### Pagination modes

- Requests without `page` use cursor pagination, with or without `genre`: follow `next`, whose `cursor` is opaque and
  versioned. Pages follow `ordering`; without it they sort by `uuid`, or by `title` with `artist`. `page`, `totalPages`
  and `previous` are null, and so is `overallTotal` unless `with_total=true`.
- `from=<song uuid>` starts the first cursor page at that song (included) in the active order; 404 if it is not in the
  filtered list. `next` replaces it with the cursor, so it is rejected together with `cursor`. With `from`,
  `with_total=true` counts the songs from that one on, and `next` drops `with_total`.
- A cursor is only valid with the `ordering` it was issued for. An invalid or mismatched cursor returns 400.
- Numbered pages (`page`, `page_size`; deprecated) include a total by default. Use `page` with `with_total=false` to
  skip the count; both `overallTotal` and `totalPages` are then null, and without `ordering` these pages sort by `uuid`.
  `ordering` and `from` are honored, and `from` starts at the anchor in that active order.
- `playable_first=true` lists the songs playable for the viewer (`playable=true`) first, then the others (`playable=false`),
  each part in the active `ordering`; absent or `false` keeps the order unchanged, another value returns 400. Cursor
  pages walk the two parts in turn, and the cursor carries which part it is in: a cursor issued with `playable_first` is
  only valid with it, and the reverse returns 400. Numbered pages sort on the part first, then by the active ordering. `from` is rejected with `playable_first` (400).
- `with_total` accepts only `true` or `false`. `pagination=cursor` is deprecated and has no effect; another
  `pagination` value, or `cursor` with `page`, returns 400.

#### Rate limit

Non-admin callers share one `songs-list` budget (120/min) across the list (`GET songs/`) and selection
(`GET songs/selection/`) reads: per client address when anonymous, per user otherwise, and a separate key for the
pipeline. A refused read answers `429` with `Retry-After` (seconds) before it reads the genre graph; retry after that
delay. Admins are exempt. Detail and write actions are not throttled.

#### List by artist

An explicit `page` selects the numbered pagination used by released artist panels and playback queues. This mode
accepts `playable`, `playable_first`, `genre`, `from`, `coverage` and `subgenres`, with the same filters as the general
song list. With `playable_first`, cursor pages leave the artist index for the general cursor query, as any other filter does. Its
response includes page numbers and, by default, the total.

A numbered page with `ordering` set to `title` or `-albumYear`, and no parameter other than `artist`, `ordering`,
`page`, `page_size`, `with_total`, `from`, `playable` and `playable_first`, is read from the artist index below. Any
other parameter or ordering takes the general song list. With `playable` or `playable_first`, the index serves only once
it is built for the deployed definition, so after a deployment that changes it these pages use the general list until
`manage.py rebuild_artist_song --if-stale` has run. After rolling the deployment back and forward again, run it without
`--if-stale`: the older code writes rows without their playback availability, and the stored fingerprint stays current.

`GET {base}?artist=<uuid>&ordering=title|-albumYear&cursor=<opaque>&page_size=<n>`

Without `page`, pages are cursor pages as above, ordered by `title` unless `ordering` says otherwise. When the request
has only `artist`, `ordering` (`title` or `-albumYear`), `from`, `cursor`, `pagination`, `page_size` and `with_total`,
it is read from the artist index below, which suits large artist catalogues. Any other filter or ordering takes the
general cursor query. Songs without an album year come last under `-albumYear`.

The indexed page is read from `grow_artist_song` (one row per artist and credited song, with the title and album year sort
keys and the playback availability), so the cost of a cursor page stays flat for an artist with 100 k+ songs; a
numbered page sorts that artist's rows only. The songs and artists merges keep it current in their
transaction, and so do the song, album and credit ORM writes. While it is unbuilt the merges skip it, and the endpoint
returns 503 (no fallback to the unindexed query). `manage.py rebuild_artist_song` builds it; `--check` prints the drift
from the songs and fails if there is any.

#### Import

See the songs import runs in the [README](../../README.md#api) and `grow/track/bulk_import/`.

The legacy song import protocol resolves a single genre by name or QID. Creating a legacy run returns 400 once the semantic reference graph exists. A worker also checks this condition under the catalogue publication gate before merging a previously staged run. If a graph was activated during the upload, the attempt fails before changing catalogue data. Rejected run creation preserves existing uploads. A legacy run staged before graph activation is rejected at commit without enqueueing a worker or changing catalogue data; a later valid run abandons and cleans up its staging.

Semantic staging is a preview: uploads are accepted, but **commit remains disabled** until catalogue and search publication share the semantic assignment authority. Do not activate a production graph or change the pipeline uploader on this basis.

Create a semantic run at `POST songs/import-runs/` with `mode`, `graphRevision`, `membershipRevision` and `expectedParts`. Both revisions must be the explicitly reviewed UUIDs from the reference graph API; a stale review returns 409 before abandoning existing uploads. `expectedParts` declares the number of zero-based parts in each stream, for example `{"songs": 2, "assignments": 2}`. A delta also declares `deletions` as 0 or 1; an empty delta explicitly declares all three counts as 0. Full runs require at least one song part.

Upload song parts as before. Upload assignment parts to `PUT songs/import-runs/<runId>/assignments/parts/<n>/`, as gzip NDJSON. Each line contains `musicbrainz_recording_id` and `assignments`, a complete identity-to-evidence map with zero or one identity:

```json
{"musicbrainz_recording_id":"b1a9c0e9-d987-4042-ae91-78d6a3267d69","assignments":{"LOCAL:dub":[{"decisionId":"review-123","source":"curation","rationale":"Reviewed attribution"}]}}
```

A song has at most one directly assigned genre; several independent evidence decisions may support that genre. Semantic parent genres are inherited through the graph, with duplicate paths counted once. Rows assigning two identities are rejected, including for locked songs. An explicitly unassigned song has `"assignments": {}`. Every imported song, including a manually locked song, needs exactly one complete assignment row. Unknown/retired identities, conflicting or changed evidence, duplicate assignment rows and duplicate JSON object keys are rejected. Locked songs retain their current assignments and history after validation of the uploaded set.

Uploading a part replaces that part and its durable receipt in one transaction. Upload, commit and abandonment serialize on the run, and a body still being spooled is rechecked before COPY. Commit checks every declared receipt against staging row counts, so a PostgreSQL restart that truncates the unlogged staging tables requires reupload rather than silently treating missing data as an empty delta. Abandonment and finalization remove all staging streams and receipts together. The queued merge repeats completeness validation before business writes.
