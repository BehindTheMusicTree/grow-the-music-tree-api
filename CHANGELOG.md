# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## Guidelines for Contributors

- Add entries to the `[Unreleased]` section under the appropriate category: `Added`, `Changed`, `Improved`, `Deprecated`, `Removed`, `Fixed`.
- Group related changes together; write clear, user-focused descriptions rather than raw git log dumps.
- Mention tests within the related feature or fix entry — "Test" is not its own category.

## [Unreleased]

### Improved

- Artist search (`artists/search/`) no longer reads every fuzzy match on a cold cache (#1097): names starting with the query are read by popularity through a new index (migration `0250`), and similar names and aliases only when these are fewer than `limit`. A name starting with the query as a whole word now ranks before one starting with it as part of a word, whatever its aliases, and `matchedAlias` is null for names starting with the query. A query over the 3 s budget returns 503 `query_timeout`.

### Added

- **Breaking**: every place of the region reference has a permanent `tmtId` (#1098), minted by `seed_region_reference`, kept across changes of name, date, source or outline, and handed over by a `rename` decision. A `--decisions` entry with a `replacedBy` requires `operation` (`rename` or `merge`), and a `place_reference` place requires `identifiers.wikidata`.
- Curated place IDs follow redirects when read (#970): `place_anchorings`, `genre_origins`, `song_origins`, `combined_genre_targets` and `identity_places` keep their stored ID, while checks, alerts, the curation export and the graph import comparison use the current one. Curation entry responses gain `placeResolution`, and the new public `GET /v1/regions/map/resolve/?id=` returns the current ID of a place. Writes naming a retired or unknown place, or a place another row of the same genre or identity already resolves to, are refused; two `combined_genre_targets` rows resolving to one place raise the `place_redirect_conflict` review item. Migration `0248` only changes choices.
- New `gold` curation lists for combined genres (a genre at a place), exported by `GET /v1/curation/export/` and editable through `curation/<list>/entries/`: `song_origins` (the place a song comes from, one row per song, empty for no origin) and `combined_genre_targets` (the genre the songs of a genre from a place get, empty to force a generated one). Places are checked against the region map and overviews are refused; a genre excluded from the tree cannot be named. The `LOCAL:combined-` id prefix is reserved for the combined genres Gold generates. The export requires both lists, including when empty; strict consumers must update together with Grow. Migration `0244` (#1082).
- The artist import stores `places` (every MusicBrainz and Wikidata place of an artist, `the-music-tree-grow-contracts`) and `GET artists/<uuid>/` serves them all, sources that disagree included (#837). A repeated place on one artist is refused with 400, and parts without the key import as an empty list. Migration `0254` adds `grow_artist_place`.
- The `identity_languages` geohistory curation list associates ISO 639-3 languages with identity periods without inferring any places. The export requires the new list, including when empty; older strict consumers must update together with Grow.

- New `identity_periods` and `identity_places` geohistory curation lists: the cultural identity registry (periods of an identity with their adjective, and the places each is established in), exported by `GET /v1/curation/export/` and editable through `curation/<list>/entries/`. Every write checks the whole registry (ids, one kind per identity, no overlapping periods, known periods); creating or editing also checks that a place exists on the region map during the period and that an adopted overview is known; an adopted overview addition cannot be removed, renamed or turned into a genre, and a Wikidata remap that would invalidate the registry goes to review. The `LOCAL:identity-` and `LOCAL:intersection-` id prefixes are now reserved for generated nodes, like `LOCAL:region-`.
- The version 2 region map import accepts and serves the historical tileset (`historicalTileset`, `historicalAttribution`) and, per region, the years with a historical outline (`outlinePeriods`, `[start, end)`) (#665).
- `seed_region_reference <path|-> [--dry-run]` publishes the places of a pipeline `place_reference` document as a region edition, only the differences from the current one, and writes nothing when refused or on a dry run; `scripts/compare_place_seeds.py` lists the differences between two seeds (BehindTheMusicTree/grow-the-music-tree-api#808). Publishing a change of places only re-checks the shape of the changed ones.
- The `places` reference domain: a `place_reference` document (`the-music-tree-grow-contracts`) describes the places, their dated parents, partitions and outline recipes; the reference refuses any batch that breaks one of its rules, and refuses to retire a place a genre still cites. Places stay owned by the pipeline until a seed takes them over (#808). A `root` place (no administrative parent) may sit in a cultural or macro region (#808).
- `/v1/reference/changesets/` (curators and admins) creates, edits, previews, publishes, reverts, abandons and exports changesets of the reference, and `/v1/reference/editions/{regions|genres}/` (pipeline key, curators and admins) lists and exports the published editions with their licences. The `changeset` and `reference_edition` contracts are published in `the-music-tree-grow-contracts`. There is no edition to read until one is published. Requires `GROW_ENVIRONMENT` (`local`, `staging` or `production`); migration `0237` (#1027).
- `POST /v1/curation/source-differences/` (pipeline key or admin) stores the differences between the sources and the place registry, each report replacing the previous one, and `GET` lists them for admins, filtered by field and source, with the date of the last report (BehindTheMusicTree/the-music-tree-pipelines#970). The `source_differences` contract is published in `the-music-tree-grow-contracts`.
- Reference engine `grow/reference/`: a changeset publishes the complete, immutable region and genre editions in one transaction, with per-object conflict detection, revert, and a per-domain owner (`pipeline` or `grow`); tables of migration `0235`, protected by triggers. No public behavior changes (#1026).
- Curation entry responses expose `pendingGenreCreation`, true for a declared genre no import has created yet, so a client offers its cancellation only then (#1001).
- Genre responses expose typed `classificationParents` and the unique `classificationRoot`; search also exposes this root. The genre tree (`genres/tree/`) adds `edges[].type` and `nodes[].classificationRootId`; Existing display hierarchy fields remain available but are deprecated. Migrations `0229`–`0230` backfill the projections from the published graph (#895).

### Changed

- Before rolling back to an image without migration `0254`, reverse it with the current image: the old artist merge would fail on the foreign key of `grow_artist_place`. After redeploying, remove the synced `3_artists_snapshot.parquet` baseline to force a full artist import (#837).
- Migration `0253` drops the unused `grow_song_order` and `grow_song_order_state` tables, which nothing reads or writes anymore (#996). Before rolling back to an image that still writes them, reverse it with the current image; it recreates the tables empty.
- The artist import holds the catalogue write lock through its merge so album-year updates and concurrent song edits cannot leave stale artist sort keys (#996). Admin and curation writes that need the lock wait and may return 503 if they time out.
- `GET /v1/library/songs/selection/` accepts only `ordering=title`, and only with `artist`: `-title`, `albumYear`, `-albumYear`, `title` without an artist and a blank `artist=` answer 400, because ordering a whole large genre exceeds the statement timeout (#1095, #996). The endpoint is not in a stable release yet; users of the `next` client see the narrower `ordering` type. `GET /v1/library/songs/` keeps its four orderings.
- **Breaking for a strict consumer:** a `place_reference` place requires `periodOutlines` (its dated historical outlines), and a `ne_units` recipe replaces `unions` with `members` and `adminUnits`; `the-music-tree-grow-contracts` also adds the `region_outlines` schema, `drawing_fingerprints` and an optional region `outline` state. Region places are checked again under `places-3` (BehindTheMusicTree/the-music-tree-pipelines#884).
- Region reference publications track place redirects and retirements with a reason. `seed_region_reference` no longer silently retires places missing from a document: it requires an unambiguous region-map alias or an explicit decision, and never chooses a period for a split QID. A retired value sent to `/v1/reference/changesets/` now requires `retirementReason` (#970).
- A global genre's song list, grouped selection counts, `tracksCount`, link suggestions and artist `songsCount` default to `subgenres=all` (the extended selection) instead of `global`, so they include the songs of its expressions. Explicit `subgenres` values keep their meaning (#1082).
- The request body limit rises from 20 MB to 64 MB, for the reference graph import carrying the combined genres (#1082).

### Deprecated

- The `origin` field of `GET artists/<uuid>/`, replaced by `places`; it will be removed once clients have migrated (#1086).

### Breaking

- The published graph is the only source of genre placement (#896). `GenreSimple` drops `parent` and `primaryParents`; `GenreDetailed` drops `parent` and `root`; `GenreSearchResult` drops `root`. `GET /v1/genres/` no longer filters by `parent`. The selection tree drops `displayParentId`, `rootId` and untyped edges. Admin reparenting still takes `parent` but writes curation rules only; reads change after graph publication. Setting `side: pop` on an unpublished genre, or one whose own or root's move is not published yet, returns 400. Skips the deprecation release: 19.0.0 is already a major. Migration `0245` clears the legacy placement columns for genres only; tags keep their hierarchy.
- Genre graph import: a genre left without a graph node once the mapping is applied, excluded ones included, now fails the import with `GraphValidationError: Genres without a node in the reference graph (…)` (the first 20 by name and UUID, all of them in the worker log), before anything is written; a replay of the current graph fails too. Grow no longer keeps and re-places such genres, and the `genre_not_in_graph` review item is removed (migration `0241` deletes its rows).
- `POST /v1/genres/` answers 405 (#945): create genres through `POST /v1/curation/genres/`, and the next graph import writes them. A genre without a `wikidataId` is no longer adopted as a `LOCAL:` node, so reparenting a genre under one answers 400 on `parent`. `GenrePost` leaves `openapi.yaml` and the API client.
- Playlists are removed (BehindTheMusicTree/grow-the-music-tree-api#805, BehindTheMusicTree/the-music-tree-core#401): every `/v1/playlists/`, `/v1/manual-playlists/`, `/v1/genre-playlists/` and `/v1/tag-playlists/` route answers 404. `criteriaPlaylist` (`CriteriaDetailed`, `GenreDetailed`), `genrePlaylistUuid` (`GenreSearchResult`) and `playlists` (`SongDetailed`, `SongFull`) are removed. `ArtistGenreCount` (`artists/<id>/genre-counts/`) replaces `genrePlaylist` with `genre` (`null` for songs without a genre) and drops `tracksCount`, `genreOnlyTracksCount` and `genreAndSubgenresTracksCount`. List a genre's songs with `library/songs/?genre=<uuid>`. Migration `0239` drops the playlist tables and is irreversible. Skips the deprecation release: 19.0.0 is already a major.
- The `entity_kind` of the `entity_additions` and `entity_period_splits` curation lists is `subdivision` instead of `admin_unit`, which is now refused; migration `0233` renames the existing entries and reverses (#1009). The pipelines must pin the matching contracts version before their next curation ingest.
- An overview can no longer be classified under another overview by hand: `POST`/`PATCH /v1/curation/edges/` answer 400 on `targetItemId` for a `classification` `assert` between overviews, and `import_curation_csvs` refuses new ones. Pin a Wikidata overview to its place in `tradition_placement_overrides` or correct the place hierarchy instead. Stored rows stay readable, exportable and deletable, and can still be reimported and rewritten internally (#992).
- A genre can no longer be classified under an overview by hand: `POST`/`PATCH /v1/curation/edges/` answer 400 on `targetItemId` for a `classification` `assert` from a genre to an overview, and `import_curation_csvs` refuses one too. Anchor the genre on its place in `place_anchorings` instead. Stored rows stay exported and deletable, and can be switched to `prohibit` or retargeted to a genre; editing only their `reason` is refused. A Wikidata redirect that would move a genre's parent onto an overview becomes a `redirect_conflict` review item (#622).
- `hasNameConflict` leaves `GenreSimple` in `openapi.yaml` and the API client (BehindTheMusicTree/grow-the-music-tree-api#885): nothing sets the flag since the tree import was removed. Responses still send it until clients have dropped it; the field and the name conflict review are removed next. Skips the deprecation release: 19.0.0 is already a major.
- `POST /v1/genres/{uuid}/alias-of/` and `GET /v1/genres/{uuid}/alias-of/preview/` are removed (BehindTheMusicTree/grow-the-music-tree-api#945): every graph genre now carries a `wikidataId`, so no genre qualifies. Merge a genre with a `genre_merges` curation entry, which applies at the next import. The `genre_alias` list and its data are unchanged. Skips the deprecation release: 19.0.0 is already a major.
- The graph import sets a genre's `wikidataId` to its graph identity, so it can be a `LOCAL:` key, not only a Wikidata QID (BehindTheMusicTree/grow-the-music-tree-api#945): link to Wikidata only when it starts with `Q`. Admin placements, renames and side changes of `LOCAL:` graph genres are now recorded as curation rules, so reparenting a regional one answers 400; their summary and exclusion still only lock the row. Songs can now be assigned to a `LOCAL:` genre, except an overview. Migration `0225` widens the column to 255 characters and fills bound genres.
- Graph publication rejects global genres with more than one classification parent, including parents that reach the same root. An overview under its successor no longer appears in `unexpectedRoots`; `unexpected_root` review alerts now count unplaced descendants (#895).
- Regional overviews can no longer be created by hand: they come from place anchors, so anchor the genre on its place in `place_anchorings` instead. The curation endpoints answer 400, and `import_curation_csvs` and the admin refuse, a `genre_additions` row with `is_overview: true` whose key is not already a stored overview (`LOCAL:` id or QID, creation, flip or rename), a new `LOCAL:region-*` genre row, and a new `LOCAL:` row in `overview_reclassifications` (an existing Wikidata item stays allowed). Stored overviews stay readable, exportable, editable and deletable. Importing the seed CSVs fails on a database lacking its overview rows. An admin-created genre named `Region …` is now minted as `LOCAL:genre-region-…` (#864).
- Generated `LOCAL:region-*` overviews can no longer be replaced or removed by hand-written curation rows without grow's consent: `synthetic_overview_resolutions` refuses `action: replace`, `remove` needs an open `synthetic_overview_orphaned` alert on the overview, and a `genre_merges` row with such a source answers 400. Use `POST /v1/genres/{uuid}/merge-overview/` to merge one (BehindTheMusicTree/the-music-tree-pipelines#537, #630, #629).
- The `region_parent_overrides` curation list is now `child_id, parent_id, action, reason` (`action`: `add` or `remove`) instead of `child_id, parent_id, start_year, end_year`: a parent link has no date, it holds while both regions exist, and a transfer between coexisting parents is a period split of the child (BehindTheMusicTree/the-music-tree-pipelines#766). Both ids accept a period id (`Q123@1918`) or a Glottocode. Migration `0223` refuses to apply or reverse while a row of the list is stored: export and delete the rows first. Add no row until the pipelines read the new shape, their ingestion refuses it before that. Covered by `tests/integration/curation/test_region_parent_overrides.py` and `tests/unit/migration/test_region_parent_overrides_action.py`.
- Region map graph version 2 (`region_map_graph` contract, BehindTheMusicTree/the-music-tree-pipelines#767): every region now requires a `kind` (`macro_region`, `country`, `subdivision`, `cultural_region`, `city` or `district`), `parents` entries are `{id, relation}` without `startYear`/`endYear` (a link holds while both regions exist), only macro-regions and cultural regions may take `world`, `relation` is `political` or `cultural` for every kind, a `district` needs a `city` or `district` among its parents, only districts and cities may sit under a `city`, a `bbox` of zero width and height is a point drawing, coverage is required in every selectable year, and `buildYear` must be within the selector bounds. `members` is the lineage of a region: each member is a region of the graph, listed at most once, in chronological order, with the dates of those regions, ending with the region itself; `periodIds` names regions of the graph. The semantic error messages read `<id>.<field>: ...`. Version 1 imports are unchanged; a version 2 import now refuses the previous version 2 shape (no `kind`, dated parents). Covered by `packages/grow-contracts/tests/test_region_map_graph.py`.
- `regional_anchorings` is frozen: creating a row is refused. Each row became a `place_anchorings` row (migration `0221`), and the overview classification it asserted is now prohibited, so the overview edge stays descriptive. Reversing `0221` removes only the rows it created, and refuses without deleting anything when a curator added, moved, edited, deleted or renamed one of them since (#910).
- Region map indexes (`region_map` contract) and genre graphs (`region_map_graph`, version 2) must carry the `sources.geography` block (notice, `databaseLicense`, `dataOffer`, credits); an import without it is refused. `openapi.yaml` lists `sources` as required on `RegionMap` and `RegionMapGraph`. Pipelines emit it from BehindTheMusicTree/the-music-tree-pipelines#1058: release that pipelines version before any import to `main` (#754).
- The `legacy_silver` pipeline variant and the `building_wikidata_silver` step stage are removed from `stepTelemetry` (PATCH rejects them; the `variant` enum and `wikidata` stage enum shrink in `openapi.yaml` and the API client). Migration `0219` clears `stepTelemetry` on runs that carry either value, so the run history answers `null` there; the cleared telemetry is not restored by a reverse migration (BehindTheMusicTree/grow-the-music-tree-frontend#783). Covered by `test_rejects_invalid_step_telemetry` and `tests/unit/migration/test_clear_retired_silver_telemetry.py`.
- Legacy tree routes are removed: `GET /v1/tags/tree/` and `POST /v1/{genres,tags}/tree/import/` now answer 404 (previously 405). `GET /v1/genres/tree/` serves the reference genre graph. The `GenreTree` schemas are gone from `openapi.yaml` and the API client. Migrations drop `grow_genre.last_seen_run_id` (grow 0211) and the kit's `the_music_tree_genre_kit_importrun` table (kit 0033, `run_before`). These drops are destructive: the data does not come back on reverse migration.
- The kit's `Track.genre` column is dropped (BehindTheMusicTree/grow-the-music-tree-api#802, kit migration `0034`, `DROP COLUMN ... CASCADE`; Grow `0212` first rebuilds the genre membership gate trigger on the remaining columns, since the cascade would drop it). This is destructive: the legacy values are not kept, and reversing the schema restores the column without them. No reversal after Grow migration `0199`. Grow's historical migrations `0115`, `0118`, `0140`, `0141` and `0199` still read the column, so a fresh install needs every Grow migration to run before kit `0034`. Deployment: check on staging that no database function or trigger reads `the_music_tree_genre_kit_track.genre_id` before migrating, and drain running imports first (`wait_for_import_drain`).
- Song genre assignment accepts an umbrella genre (`POST /v1/library/songs/assign-genre/` returns 200 instead of 400): the response carries `warning: "umbrella"` (`null` for a leaf or an unlink), and the export still ships the assignment (BehindTheMusicTree/the-music-tree-pipelines#980, Grow #797).
- Graph imports now require contract 9 (the genre kit v0.84.1 changes ported into `packages/genre-kit`, on genre graph 0.14.0): use `expression` for a regional identity of a global genre, not cross-scope classification. Existing v8 graphs remain readable until replacement (#843). Grow uses optional `place` evidence and live label overrides to distinguish regional overview names in the tree, search and map lexicon. Unresolved groups appear as `overview_name_ambiguous` in curation review (#869). A curated `label_overrides` label that clashes with the shown label of another node is refused instead of qualified, since the curator chose it: 400 on the curation endpoints and admin renames, and a redirect conflict in curation review when a resolution remap would clash. An admin batch (`genres/name-conflicts/validate`) is judged as one write against the names shown before it, so a swap of overview labels is accepted and a refused row answers 400 `NAME_DUPLICATE` on its own uuid; a curated Wikidata genre frees its payload name for another node, and so does an uncurated `LOCAL:` genre renamed by an admin, whose new name is judged at once rather than at the next import (#873).

- The region map import accepts the dated graph version 2 (`schemaVersion: 2`, `the-music-tree-grow-contracts` 0.8.0, BehindTheMusicTree/grow-the-music-tree-api#769): one `index.json` with the dated nodes (`startYear`, `endYear`, `parents` of relation `political` or `cultural`, `members`, `drawingId`) and `genreHomes`, plus `synthesized_overview_alerts.json`. It has no `hidden_regions.json`, since the attachable places are graph nodes. Version 1 runs (three files) still import. A version 2 index served by `GET /v1/regions/map/` has no `drillable`, `childIds`, `zoneIds` or genre `rule`: a strict consumer reads `schemaVersion` first.
- Geohistory curation list `region_parent_overrides` (`child_id, parent_id, start_year, end_year`, keyed by `child_id` and `parent_id`, QIDs with optional integer years): a dated parent of a region that wins over Wikidata's links. Both bounds may be blank (an unbounded link), a child may have several rows that share a transition year, and explicit bounds must satisfy `start_year < end_year` (BehindTheMusicTree/grow-the-music-tree-api#768). It is exported by `GET /v1/curation/export/` and editable through `curation/region_parent_overrides/entries/` and the admin.
- `GET /v1/regions/map/attachable/` lists version 2 nodes with `startYear` and `endYear` in place of `kind` and `hidden`.
- Migration `0207` drops `grow_region_map_snapshot.hidden_regions_checksum` after checking that the stored region map files match the snapshot, and refuses to run otherwise. The reverse migration refills it from the stored files, and refuses when the snapshot has no stored index, when more than one file besides the index is stored, or while the latest index is version 2 (the previous readers cannot serve its attachable targets): re-import a version 1 region map before reversing. Deployment: applied on staging after the merge; on prod it follows the #769 cutover (drain running imports, stop the previous readers and workers, then migrate).
- Gold curation list `genre_retirement_wave_approvals` (`fingerprint, reason`, keyed by `fingerprint`, a 64-character lowercase SHA-256): Gold holds a genre retirement wave above its guard and releases it only when its fingerprint is listed here (BehindTheMusicTree/the-music-tree-pipelines#845). The curation export always carries it, even when empty.
- Geohistory curation list `iso_3166_qids` (`code, decision, wikidata_id, reason`, keyed by `code`): the ISO 3166-1 alpha-2 and ISO 3166-2 association of each code to its Wikidata item (`map`) or to no item (`unmapped`), edited in grow instead of the pipelines' `iso_3166_qid_review.csv` (#810). Writes are checked per rule (code shape, decision, `wikidata_id` required for `map` and empty for `unmapped`), and a stored row that breaks a rule blocks the export with a 409. The list is part of the curation export, its schema, the curation list choices, `openapi.yaml` and the generated client; the seed follows once the pipelines' review file is complete. Pipelines must bump `the-music-tree-grow-contracts` to `0.8.0` (or a `0.8.0.devN` prerelease on staging) before the next run, because their strict schema rejects the export until then. Covered by `packages/grow-contracts/tests/test_curation_lists.py`, `tests/integration/curation/test_curation_api.py` and `tests/integration/curation/test_rule_set.py`.
- `TRUSTED_PROXY_COUNT` is required at startup (#811): the API and worker refuse to start without a non-negative integer, so every environment must set it (`0` when clients connect directly). Anonymous search throttles now take the client from this many trusted proxy hops in `X-Forwarded-For`.
- `GET /v1/genres/selection-tree/` moves to `GET /v1/genres/tree/` (BehindTheMusicTree/grow-the-music-tree-api#662), without an alias; in `@behindthemusictree/grow-api`, `zV1GenresSelectionTreeRetrieveResponse` and the `V1GenresSelectionTreeRetrieve*` types become `zV1GenresTreeRetrieveResponse` and `V1GenresTreeRetrieve*`. Each node now also carries `side`, `isUmbrella`, `wikidataId` (nullable) and `viewsCount` by genre UUID; `displayParentId` and `edges` are unchanged. `viewsCount` is the YouTube views of the genre's playable songs, descendants included.
- The curation export requires `location_aliases` (BehindTheMusicTree/the-music-tree-pipelines#869), even when empty. Each rule maps one Wikidata place QID directly to its canonical place QID; self-aliases, duplicate aliases and chains are rejected. The rules do not select facts or geometry. Before resuming pipeline runs, deploy Grow with the matching pipelines implementation and contract pin; changing the pin alone does not consume the new rules.
- The genre graph is built to contract 8 (BehindTheMusicTree/grow-the-music-tree-api#799, kit `the-music-tree-genre-kit` v0.82.0): an overview is umbrella exactly when it has a member (a `classification` child). `GET /v1/genres/graph/` drops `overviewType` and `overviewProvenance` from its nodes, and `contractVersion` is 8. A contract 7 graph is refused and a contract 8 graph is refused by contract 7 readers, so the pipelines Gold export must move in the same window (BehindTheMusicTree/the-music-tree-pipelines#751). Kit migration `0032` rewrites the stored revisions; migration `0200` resyncs `Genre.is_umbrella` from the node flags, which 46 staging overviews change from umbrella to plain target. Covered by `tests/integration/genre_graph/test_genre_umbrella_contract_8_migration.py` and the reference graph tests.
- The legacy `Track.genre` authority is removed (BehindTheMusicTree/grow-the-music-tree-api#521): a song's effective genre comes only from its `grow` attribution, so a song the graph does not attribute has no effective genre. `POST /v1/genres/graph/assignments/restore/` is removed. `songs/assign-genre/` answers 400 when the graph rejects the assignment, and `songs/assign-genre/undo/` answers 409 when the song changed since. Migration `0199` refuses to run while a canonical song has a legacy genre and no `grow` dataset exists: import the reference graph first.
- Genre playlists list their tracks in track id order with `position: null` (BehindTheMusicTree/grow-the-music-tree-api#694). Their membership rows no longer hold a play-order position: imports, song writes, genre reparenting and root deletion insert or move them unpositioned, and migration `0198` clears the positions that existing genre rows carry (its reverse renumbers them by track id). Every playlist `{uuid}/tracks/` accepts `after=<track uuid>` (exclusive, for walks) beside `from=`; the two cannot be combined. Manual, tag and other non-genre playlists keep their play order. Ships with the kit `the-music-tree-genre-kit` v0.81.0 (BehindTheMusicTree/the-music-tree-genre-kit#394) and `@behindthemusictree/app-kit` 47.0.1 (BehindTheMusicTree/app-kit#651), whose track `position` is nullable: the frontend bump must reach prod before or with this release. Covered by tests in `tests/integration/criteria/playlist/test_genre_playlist_tracks.py`, `tests/integration/track/song/test_song_import_runs.py`, `tests/unit/model/track/test_track_manager.py` and `tests/unit/migration/test_null_genre_playlist_positions.py`.
- The `place_relation_overrides` curation list is removed (BehindTheMusicTree/grow-the-music-tree-api#789): it leaves the curation list choices, the `curation_export` response and schema, the entries endpoint and the generated client. Spatial containment is decided in `the-music-tree-pipelines` (its geohistory `place_containment.csv`, BehindTheMusicTree/the-music-tree-pipelines#825), which no longer reads the list. Migration `0196` deletes its entries and review items without history entries; the prod rows were archived before the release, and that archive is their record. Pipelines must pin the published `0.7.0.devN` and drop the list (BehindTheMusicTree/the-music-tree-pipelines#824) before the next staging run, or their `curation.ingest` fails.
- The region map index carries a required `genreHomes` (BehindTheMusicTree/grow-the-music-tree-frontend#698): by genre item ID, the regions that selecting the genre selects on the map, a global genre's countries of origin and a regional genre's own anchor places, never those inherited from an ancestor. The import refuses an index without it, a home naming an unknown region, or a home genre missing from grow, and `GET regions/map/genres/` also lists the home genres, so a global genre listed on no region (rock) still resolves. Indexes stored before the change are still served as legacy indexes. Shipped in `the-music-tree-grow-contracts` 0.7.0, `openapi.yaml` and the generated client; the pipelines must emit `genreHomes` before their next run. Covered by tests in `packages/grow-contracts/tests/test_region_map_index.py`, `tests/contract/test_gold_region_map_contract.py` and `tests/integration/region_map/test_region_map.py`.
- Geohistory curation list `entity_period_splits` (`wikidata_id, start_year, end_year, entity_kind, reason`, keyed by `wikidata_id` and `start_year`): one Wikidata item stands for dated entities `<QID>@<start_year>`, so a period id such as `Q33946@1918` is accepted by `ENTITY_ID_PATTERN`. The list is part of the curation export, its schema, the curation list choices, `openapi.yaml` and the generated client; a row whose `end_year` is not after its `start_year` answers 400 on `end_year`. Pipelines must bump `the-music-tree-grow-contracts` to a `0.7.0.devN` prerelease before the next staging run and to 0.7.0 before the next prod run; until then their export is rejected by the strict schema (the new list is not in their pinned one). Covered by tests in `packages/grow-contracts/tests/test_curation_lists.py` and `tests/integration/curation/test_curation_api.py`.
- `GET curation/history/?list=` accepts only current lists and `genre_edges`; a retired list name returns 400.
- Dropped the legacy criteria lineage (#742): migration 0193 removes `grow_criteria_lineage_rel`, `grow_criteria_additional_primary_parents` and `grow_criteria_secondary_parents` (irreversible for their derived, stale data; back them up before deploying). The kit is bumped to v0.80.0, which has no lineage or multi-parent links, and the catalogue benchmark harness no longer restores these tables. Tests build the graph through explicit extra parents instead of the removed M2M.
- Removed the legacy genre-tree import routes, the `genre_trees` import kind, and the admin secondary-parent mutation (#742). The legacy `GET {genres,tags}/tree/` and `POST {genres,tags}/tree/import/` routes now return 405. Genre and genre playlist responses report `primaryParents` from the reference graph; tags keep their tree parent. `secondaryParents` is no longer returned. The graph import does not carry images, `side`, or summary source URLs.
- The `entity_membership_overrides` curation list is removed (BehindTheMusicTree/grow-the-music-tree-api#749): it leaves the curation list choices, the `curation_export` response and schema, the seed and the generated client. Zone members now come from their composition in `the-music-tree-pipelines` (BehindTheMusicTree/the-music-tree-pipelines#721), which no longer reads the list. Migration `0189` refuses to run while an entry of the list remains, so delete them through `curation/entity_membership_overrides/entries/` first. Tests cover the migration and the export without the list.
- The `entity_cultural_roles` and `cultural_membership_overrides` curation lists are removed (#700): they leave the curation list choices, the `curation_export` response and schema, the seeds and the generated client. Both were empty on staging and prod. Release `the-music-tree-pipelines` (which no longer reads them) to prod before this change reaches prod, or its `curation.ingest` fails. Migration `0188` refuses to run while an entry of either list exists.
- `GET regions/map/genres/` no longer returns `wikidataId` (#726). The deprecated alias carried the item ID, so a genre with a locally generated identity was served with a `LOCAL:` value as its Wikidata ID; clients join on `itemId` and read the Wikidata ID from `genres/<uuid>/`. Removed from `openapi.yaml` and the generated client. Covered by tests in `tests/integration/region_map/test_region_map.py` and `packages/grow-api-client/test/contract.test.mjs`.
- Songs import commit no longer counts the staged rows (#721). The request still answers 400 for missing receipts and for a part whose staged rows were wiped (for example by a Postgres crash), but a count that drifted without a wipe is now checked by the merge worker: the attempt fails with `Staged parts were lost or changed; upload the declared parts again` (read it through the status endpoint), applies nothing, and deletes the run, so the pipeline re-uploads. Tests cover the cheap check, the absence of `COUNT`/`GROUP BY` on staging in the commit request, and the worker failure.
- `entity_additions` no longer accepts the `historical_country` entity kind (a former state is a `country` dated by its time span, #586): it is removed from the curation list choices, the `curation_export` schema, `openapi.yaml` and the generated client (`entity_kind` enum). A request with it answers 400. Shipped in `the-music-tree-grow-contracts` 0.5.0. Covered by a test in `tests/integration/curation/test_curation_api.py`.
- Genre closures are read from the reference graph instead of the legacy parent links (`parent`, `additional_primary_parents`, `secondary_parents`): catalogue and membership counts (genre playlist list, tree, detail and tracks, `subgenres` scopes, `artists/<id>/genre-counts/`), the songs import merge and the umbrella leaf check now roll up to every classification ancestor. In `genre-playlists/` and `genre-playlists/tree/` rows, `criteria.primaryParents` lists all the graph classification parents, sorted by name, and `criteria.secondaryParents` is always empty. A genre without an active graph node counts only itself. Song writes through the API follow the same ancestors: a song joins the playlists of its genre and of every graph ancestor, and its genre playlist memberships are realigned on each genre or playability change. An admin-created sub-genre without a graph node still counts as a child in the umbrella leaf check; admin hierarchy edits otherwise reach the closures at the next graph publication. The artist-filtered genre tree keeps the display-parent chain of every kept row. Field names and the OpenAPI schema are unchanged. Migration `0177` bumps the genre tree version when the graph is republished. Migration `0178` adds `GenreClassificationParent`, the classification parents between canonical genres projected at each graph publication (backfilled from the published payload, tracked by the tree version): genre playlist summaries read the closures and parents of the selected genres in their single input statement, so a detail request costs no query more than before, cold or after a write, and nothing parses the payload per request. Migration `0179` adds a `closure_token` to the genre tree version, bumped only by writes to the published graph and the canonical genre rows mapped onto it: the closures are cached per process on that token, so song and membership writes keep them warm and a summary rereads only the closures of genres it has not cached yet. Migration `0180` adds `GenreClosure`, the closures between canonical genres keyed by the ancestor's playlist and projected at each graph publication (backfilled from the access rows): summaries read it in place of joining the graph, node and genre tables, which cost planning time on every request and misplanned large closures such as World music. A cold `genres/tree/` takes 7 queries instead of 6; artist genre counts take 3 instead of 4. Covered by tests in `tests/integration/genre_graph/`, `tests/integration/criteria/`, `tests/integration/track/song/test_song_import_runs.py` and `tests/integration/perf/test_query_budgets.py` and `tests/unit/migration/test_genre_classification_parent_backfill.py` and `tests/unit/model/test_table_names.py`.
- `genre_additions` replaces the curation lists `global_parent_additions`, `regional_overview_additions` and `local_identities`: one row per `LOCAL:` node with `item_id`, `is_overview`, `label` and the `decision_id`/`decision_source`/`reason` provenance, so a node is declared once instead of in an addition list plus an identity. Migration `0174` merges the three lists (an identity without addition row, a kind other than genre/overview, a key in both addition lists or a reused decision id abort it; an addition without identity gets `migration-genre-addition-<slug>`), `0175` updates the list choices. The curation export, the seed CSVs, `ADDITION_LISTS` and the `CurationListNameEnum` of the OpenAPI client change; the history endpoint keeps accepting the three former names for `?list=genre_additions`. `the-music-tree-grow-contracts` 0.4.0. Covered by tests in `tests/unit/migration/test_genre_additions_migration.py`, `tests/integration/curation/test_rule_set.py` and `tests/integration/curation/test_curation_api.py`.
- Gold curation list `genre_merges` gains a required `operation` column (`replace` or `merge`): `replace` gives the target the source's stable `tmtId` and redirects the target's previous id, `merge` keeps the target's id and redirects the source's. Rows without it are rejected. Pipelines must bump `the-music-tree-grow-contracts` to a release carrying the column and emit `operation` before their next import. Migration `0209` blocks the deploy while any stored `genre_merges` rule has no reviewed operation (`REVIEWED_MERGE_OPERATIONS` is empty until the staging mapping is reviewed), so the staging deploy waits for that review. A `replace` cannot be followed by a `merge` in its chain (it would not hand its id on), and two replacements into one effective target are refused even when they retire in different revisions: use `merge` for those links.

### Improved

- Reference graph publication reads only the retired nodes' song attributions, preserves evidence links when an attribution moves, and writes only changed genre projection rows. Small retirements no longer refresh statistics for the entire catalogue (#1063).
- `GET genres/tree/` is served from a cache keyed by the genre tree version token: a cache hit and a matching `If-None-Match` (304) no longer build or render the tree. The response body is unchanged; it gains `Cache-Control: no-cache`, and its `ETag` format changes, so each client downloads the tree once more. Covered by tests of hits, 304s, invalidation and snapshot consistency (#1056).
- `GET genres/tree/` and a cold `GET regions/map/genres/` lexicon sum genre views once per request instead of once per genre; responses are unchanged, covered by tests (#1050).
- Tests pin that the region map version 2 contract accepts macro and cultural regions with or without years, rejects a year that is not an integer, and that an import keeps a dated cultural region (#679).
- `GET library/songs/selection/` reads each song's genre from `membership_genre` instead of prefetching its attributions, so a page reads fewer database pages on a first read. Responses are unchanged, covered by a test (#1034).
- The unit tests of the staging measurement tool (`benchmarks/staging_plans/tests`) now run in the `pytest / check` CI job, so a change to the API thresholds or helpers it uses that breaks it is caught there. They never contact staging.
- The first read of playable songs on a genre with few of them (`GET library/songs/selection/` with `playable=true` or `playable_first=true`, default order) no longer reads most of the genre from disk: up to 5,000 playable songs, the page reads its ids from the playable index. Responses and cursors are unchanged (#1014).
- The `pytest / check` CI job is about 40% shorter: tests are sent to workers one at a time, the throwaway test databases skip disk syncs, and `test_seed.py` imports the whole curation seed less often (#997).
- The `pytest / check` CI job no longer runs an `apt-get` install that added nothing, and runs the `genre-kit` suite in parallel (#997).
- `GET /v1/library/songs/selection/?with_total=true` no longer counts a whole genre live: all, playable and unplayable totals come from the genre count projection and, from a `from` song in the default order, from indexes (BehindTheMusicTree/grow-the-music-tree-api#993). They took 12 to 15 s on the largest genre. `from` with `ordering`, `artist` and `genreless` totals are unchanged. Tests compare each total with the listed songs.
- A region map version 2 import that fails parent coverage names every uncovered year range of a region at once, not only the first, and `the-music-tree-grow-contracts` exposes the computation as `parent_coverage_gaps` (BehindTheMusicTree/grow-the-music-tree-api#935).
- `GET /v1/library/songs/selection/?playable=true&with_total=true` takes its playable total from the genre count projection (#922) instead of counting every playable song of the selection, which timed out on large Ska-style selections. A `from` page subtracts the playable rows before the anchor, counted live up to 1,024 rows; beyond that, or when the projection is not ready, the total falls back to the live count. The response is unchanged. Covered by `tests/integration/genre_graph/test_small_selection.py` (projection, fallback and cap), and by the playback total scenarios of `perf/test_latency_slo.py` (SLO pending calibration).
- `GET /v1/curation/lists/` column specs carry `choices` for the columns with a closed value set (`genre_merges.operation`: `replace` or `merge`; `global_genre_scene.scene`: `commercial` or `underground`), so the editor can require a choice (Grow #861). The `genre_merges` description now states the placement rule of the Gold stage.
- `GET /v1/genres/selection-counts/grouped/?artist=<uuid>` reads the artist's exact `(artist, node)` buckets when they are current (#857), instead of aggregating the artist's songs on every request. The response is unchanged; when the buckets are absent, unready or stale it falls back to the live aggregation and never returns 503. Migration `0206` adds `grow_artist_selection_count`, `grow_artist_selection_policy` and `grow_artist_selection_state`, maintained by the graph and song merges and by the statement triggers. Deploy note: run `manage.py rebuild_artist_selection_counts --if-stale` in a maintenance window, then `--check`; until then the artist path stays on songs. Benchmarks: the catalogue schema and restore include the three tables (rebuilt by preparation); the perf suite reports the artist grouped counts with plan guards in `tests/integration/perf/test_artist_selection_plan.py`. Covered by `tests/integration/genre_graph/test_artist_selection_counts.py` and `tests/integration/track/song/test_semantic_import_merge.py`.

- Global grouped genre counts look up one country's adjustments through an index on `country` (#854), replacing a scan of every adjustment row; the response is unchanged.
- `GET /v1/genres/selection-counts/grouped/` renders its grouped counts without the recursive camelCase pass over every row (#846): the response bytes are unchanged, and rendering the 6,261-row staging payload costs about 80% less CPU locally (`benchmarks/grouped_rendering.py`). Covered by `tests/integration/genre_graph/test_grouped_counts_rendering.py`, which compares bodies with the previous renderer and guards against the recursive pass.

### Fixed

- Artist search (`artists/search/`) no longer returns a 500 when an import deletes a matched artist during the search (#1106); that artist is left out of the results.
- Numbered artist song pages ordered by title or album year are read from the artist index, including `playable` and `playable_first`, so large artists no longer time out (#777). Migration `0252` adds a nullable column; run `manage.py rebuild_artist_song --if-stale` after deploying, outside the import window (imports and catalogue writes wait for it). Until then pages filtered by playability keep the previous query.
- Song search no longer times out with 503 `query_timeout` on a cold cache for queries such as `Billy jean` (#1089). The best ranked matches are read from two small partial indexes (migration `0249`, built concurrently) instead of fetching the 5,000 best ranked songs, and the full word read is skipped when it cannot change the results. Results are unchanged.
- Song search: the title prefix bonus is lower (200 instead of 350), so obscure titles starting with the query no longer push a very popular song matching by word, such as 'Knights of Cydonia' for 'cydonia', out of the default results (#1038).
- Song search lets popular matches outrank obscure exact titles and no longer requires a separate word starting with `s` for possessives such as `Muse's` (#1073, #1074). A common word or title start is looked up among the 5,000 best ranked songs first, so it no longer scans the best ranked part of the projection, and a title start with low-ranked songs only (`sonata`, `symphony no`) is sorted from its title range instead of timing out.
- Essential songs an admin sets with `PUT /v1/genres/{uuid}/` on a `LOCAL:` genre now write their `essential_songs` curation entries, like on a Wikidata one (BehindTheMusicTree/grow-the-music-tree-api#946): without them, a later curation write on the genre or the replacement of a generated overview silently dropped the songs. Such a request now answers 400 when a song has no MusicBrainz id, and deleting a curated `LOCAL:` genre deletes its entries. A generated overview replaced by an unchanged legacy resolution transfers its essential songs to the replacement, after the target's existing songs; removing an overview does not transfer them.
- Drafting or editing a reference changeset reads only the objects it changes from its base editions, not their whole content, which cut the memory of a draft on 45,000 places (#1060). `benchmarks/reference_memory/` measures the memory of place changesets in capped containers.
- A song write that changes no genre view no longer invalidates the genre search, region map and genre summary caches (#1055).
- Song search no longer times out on rare or misspelled words and on `playable=true` searches: the word tier reads the best ranked matches through a partial index before choosing how to read the rest, and playability is probed only for the songs about to be returned. Migration `0234` builds two partial indexes on `grow_song_search` concurrently (#655).
- Song searches (`GET /v1/library/songs/search/`) for common titles and title starts no longer time out with 503 `query_timeout` (#655): each match tier runs only while the earlier ones have not filled `limit`, with unchanged results. Migration `0232` replaces the title index with one ordered by rank and sets autovacuum thresholds on the search table; `rebuild_song_search` keeps them.
- The genreless song selection (`GET /v1/library/songs/selection/?genre=genreless`) no longer answers 503 on a large catalogue: it reads each song's genre column instead of excluding every attributed song with `NOT IN`, and its total comes from the count projection (#995).
- Docker images no longer include the developer worktrees and agent scratch files (`.worktrees/`, `.agent-tmp/`), which made local builds run out of disk (#988).
- The web container is no longer OOM-killed around genre graph requests (BehindTheMusicTree/grow-the-music-tree-api#994): Gunicorn workers fork from a preloaded master, a graph request releases the previous payload before loading the next, and glibc returns freed memory to the system.
- Django permission denials in DRF views return 401 for anonymous callers or 403 for authenticated callers; suspicious requests return 400 with a generic error. Neither exposes the original exception text (#987).
- `GET /v1/library/songs/selection/` with `playable=true` no longer counts the whole genre to give the total of a deep `from` anchor, which took 5-30 s on large genres (BehindTheMusicTree/grow-the-music-tree-api#956): playable songs are counted on a partial index by genre (migration `0231`, built concurrently), and the 1 024 predecessor cap is gone. Totals are unchanged.
- The two index-only scan tests on genre graph attributions no longer fail when another database session holds an older snapshot during their `VACUUM` (BehindTheMusicTree/grow-the-music-tree-api#932).
- Unhandled exceptions and integrity errors answered with a 500 are now logged with their traceback; the response is unchanged (BehindTheMusicTree/grow-the-music-tree-api#980).
- Resolving a genre name conflict group, excluding a genre and accepting roots now take the catalogue source gate before the curation write lock, so they can no longer deadlock with a genre graph publication (#874). Covered by `tests/integration/curation/test_lock_order_concurrency.py`.
- Curation refuses the write that would leave `genre_precedence`, `genre_disambiguation`, `genre_disambiguation_context` or `song_genre` naming a genre that a pruning list removes (the four exclusion lists and `umbrella_non_stylistic_genres`), in either order: these rows failed the pipelines Gold run. Excluding such a genre through the API answers 400 until the rule is removed, and the curation export answers 409 on a stored pair (BehindTheMusicTree/grow-the-music-tree-api#961).
- The same refusal now covers every list a pruned genre breaks: `umbrella_stylistic_genres`, `essential_songs`, `summary_overrides`, `global_genre_scene`, `global_genre_pop_side`, `global_roots`, `overview_reclassifications`, `genre_merges` (source or target), `genre_additions` and the `replacement_item_id` of `synthetic_overview_resolutions`. Curated `assert` edges are also checked against `umbrella_non_stylistic_genres`. A stored conflict makes `GET /v1/curation/export/` return 409 (#966).
- Fix playable first-page timeouts in `GET /v1/library/songs/selection/` for large genres (BehindTheMusicTree/grow-the-music-tree-api#955): in pk order, pages and the `playback totals` predecessors look up each song's node instead of joining the whole selection, and counts keep the join. A `from` song in pk order now seeks on the primary key, on `library/songs/` too, instead of reading the song table from its start. The staging plan tool measures the selection reads (`--route selection`).
- An artist's `tracksCount` and `playableTracksCount` include genreless songs (#934); `playableTracksCount` remains independent of the viewer's country and may differ from the viewer-filtered song list
- Place anchoring previews follow the region map's navigation (`childIds` and `cityIds`) instead of every zone listed above a place, so a resolved place matches where the map puts it (#865).
- Deleting a row of the frozen `regional_anchorings` curation list is refused with 400, like the other writes to it, so reversing migration `0221` finds its source rows (#915)
- A deferred deploy now retries on its own (BehindTheMusicTree/grow-the-music-tree-api#908 follow-up): `scripts/deploy-migrate.py` waits up to 30 minutes for the pipeline lock instead of trying once (the time waited comes out of the import drain's 45 minutes), and a deferred run starts `retry-deferred-deploy.yml`, which waits for that run to finish. The `*/30` cron, which GitHub rarely runs, is only a fallback; a chain that stops alerts Discord. Tests cover the wait, the chain and both workflows.
- **Deploy fence (#908):** a migration whose client dies (SIGKILL of the container, or failed cleanup) can keep its Postgres statement running after the pipeline lock is released. `scripts/deploy-migrate.py` now writes `active grow-deploy-migrate-<token>` to the mounted migration state file before each child, and restores `idle` after a clean exit, or, when a phase failed, only after `terminate_backends` confirms no backend of the token is left. A preflight runs `terminate_backends` on a fresh token before the fence closes, so a broken configuration never leaves it `active`. A non-idle state refuses every deploy until an operator recovers it. The deploy workflow requires the state file mount (`migration_state: true` in `run-coolify-oneshot`).
- Reversing migration `0221` refuses, without changing anything, when a curator rewrote one of its prohibits (decision id and reason) and the rule history shows it, instead of keeping that prohibit in force (BehindTheMusicTree/grow-the-music-tree-api#925). Covered by the reversal integration tests.
- The curation export answers again after migration `0221` copied a regional anchoring's decision id onto its place anchoring: migration `0222` gives each such copy its own decision id (`grow-914:<item>:<overview>:<place>`), keeps the frozen regional rows, does not read the region map, stops on any other id shared between the two anchoring lists and reverses to the copied id. Tests cover the 409 before the repair, the 200 after it, idempotence, refusal without changes and reversal (#914)
- Scene-split validation reads the genre graph by effective identity: a `genre_merges` source stands for its target, so a merged scene node is no longer a stray child and the staging curation export no longer answers 409 `scene_split` for a valid fixture (#860). Merge cycles are reported as `merge_cycle` and two merged sources with different scenes as `scene_conflict`. A merge source with several targets, or one chained into such a source, is unresolved: it is reported as `merge_conflict`, takes no target, and does not block unrelated edge writes. A classification cycle is detected on the effective graph, so a loop that only closes through merges (including a self loop) is refused as `classification_cycle`. A scene conflict on a parent does not block edge writes that do not touch the split, and a scene write is refused only for a split it joins, not for a stored split it parents. Completeness (a split missing its partner at full export) is not yet enforced: Gold also builds split children from Wikidata, which Grow does not see. Covered by `test_scene_split.py`, `tests/unit/curation/test_identity.py`.
- The pytest job and the image build log in to Docker Hub with a read-only token, so shared-runner pulls of `moby/buildkit` and the testcontainers images no longer fail with rate-limit errors (`python-check` v6.11.0).
- Migration `0140_song_membership_boundary` can be rerun after an interrupted attempt: each DDL step checks the catalog first, an invalid `grow_song.genre_id` index is rebuilt, and the boundary objects are recreated (#822). Covered by `tests/integration/criteria/test_0140_resumption.py`.
- Anonymous search throttles (`song-search`, `artist-search`, `genre-search`) no longer let a client get a new quota by rewriting or extending `X-Forwarded-For` (#811).
- Throttled responses carry `Retry-After`: the error envelope had dropped the header DRF attaches to a 429 (#812).
- `DELETE /v1/genres/{uuid}/` answers 400 instead of 500 for a genre bound to the reference graph, which is permanent: exclude it instead (#521). The 400 is now documented.
- A retry of a reference graph import that already produced the current revision answers with that revision instead of 409 or 400 (#793). The retry must send the same graph and retirements; the revision check, the retirement check and the import-run fast failure apply the same rule. Pipelines use this when `sync` retries after a graph import succeeded.
- Song genre statement triggers no longer scan `grow_song` when their scope is empty or small (#755). The refresh now returns on an empty scope and evaluates `grow_effective_genre` once per scoped track, joined to `grow_song` by `track_id`, instead of as a filter on the `grow_song` scan: a kit backfill that only set `is_overview` on every node ran for hours on 31M songs. Migration `0191` replaces the eight functions (reversible). Tests count the `grow_song` UPDATE statements for a non-membership node update and a non-genre track update, and check the reverse restores the `0140` bodies. It also stops the genre tree token from rotating on writes that change no genre (#743), so the two strict `xfail` tests of #743 are now plain tests.
- The admin freshness page (`GET imports/latest/`, `GET imports/`) shows the genre graph import again (#758). A pipeline graph import now records an `ImportRun` of the new kind `genre_graph` in the same transaction as its publication, `count` being the published nodes; an unchanged graph is recorded too, every node counted as skipped. Admin imports are not recorded, like the other kinds. `imports/latest/` gains `genreGraph`; `globalTree` and `regionalTree`, frozen since the tree import was removed, are now always null and deprecated (their runs are deleted by migration `0192`), to be dropped once the frontend reads `genreGraph`.
- `GET genres/<uuid>/` reads `children` and `ascendants` from the published genre graph instead of the legacy lineage table, which the graph import no longer maintains (#697). A regional overview such as music of Gascony now lists the subgenres whose display parent is elsewhere (Gascon folk music), and genres created since the graph import (34 overviews on staging) get their ascendants. `children` is the union of the graph children and the display children, plus the additional primary parents of a genre the graph does not know yet, so an admin-created genre still appears; inactive graph nodes are excluded. Admin hierarchy edits reach both fields at the next graph publication, like the other graph reads. `ascendants` keeps its shape (`ascendant`, `degree`, the shortest distance), sorted by degree then name. `GET genres/<uuid>/link-suggestions/` and the alias loop check read the same graph closure. Both fields are now marked read-only in `openapi.yaml` and the generated client. Covered by tests in `tests/integration/criteria/test_detail.py` and `tests/integration/curation/test_admin_curation_endpoints.py`; the detail query budget is unchanged.
- Opt-in PostgreSQL background delivery recovers accepted imports after abrupt worker loss (#736). The new worker resumes an unclaimed attempt, reconciles interrupted merges against the database commit receipt, and retains staging with an actionable error if delivery retries are exhausted. The legacy backend remains in place until the coordinated cutover. PostgreSQL tests kill a worker before claim, during the merge, and after the data commit.
- The first songs-panel call of a genre holding 40-100 k songs no longer takes up to 17 s cold (#732). `selected_attributions` read the attribution heap page by page; the genre kit v0.77.1 replaces the `(node_id)` index with a covering `(node_id, dataset_id, track_id)` index (migration `0029`, built `CONCURRENTLY`) and sets a 1 % autovacuum threshold so the lookup is an index-only scan. Covered by a `postgres` test asserting the plan.
- The songs panel of a small genre no longer answers 503 on a `statement_timeout` (#728). A selection of at most 300,000 songs (summed from the genre catalogue counts of the selected subtree) is paged through `pk = ANY(ARRAY(<attributions>))` instead of a semi-join the planner ran against the whole song table (Brittany, 22 songs, took over 30 s); larger selections keep the subquery. The size is a subquery annotated on the genre lookup, so the song list issues no extra query. Needs the genre kit `v0.76.0` (`selected_attributions`). Covered by tests in `tests/integration/genre_graph/test_small_selection.py` and `tests/integration/perf/test_query_budgets.py`.
- The songs panel and tracklist (`playable=true`) of a genre with 100,000 to 300,000 songs no longer time out: the selection now pages through the id array up to 300,000 songs, where the semi-join hit the 30 s `statement_timeout`. The staging measurements, and the `benchmarks/staging_plans/genre_selection.py` tool that repeats them, are in the README Performance section.
- Import cleanup no longer deletes a run's staged rows (#724): the songs, song assignment and artist staging tables are partitioned by run (migration `0186`), each run stages into its own unlogged partition, and the `drop_staging` step drops it in milliseconds whatever its size, where a full songs run left ~30M rows per table to one `DELETE`. The run row goes first, in a short transaction, so a worker killed in between leaves only an orphaned partition, which the next cleanup or run creation drops; a partition still locked by an upload after 5 s is left to the next purge. The merge now starts with `analyze_staging` so it plans on the new partitions' real sizes. Migration `0186` discards the staged rows and the pending songs and artists runs, so a merge queued before the deploy fails instead of merging an empty full run; the pipelines restart it. Covered by tests in `tests/integration/bulk_import/test_staging_partitions.py` and `tests/integration/bulk_import/test_staging_cleanup.py`.
- `POST …/import-runs/` for songs and artists no longer times out when abandoned runs hold millions of staged rows (#723): the request deletes only the abandoned runs, and the worker drops their partitions after the commit. Covered by a test in `tests/integration/bulk_import/test_staging_partitions.py`.
- A full songs import commit no longer returns 503 `query_timeout` (#721): the per-part `GROUP BY` over about 30M staged rows per stream moved from the web request (30 s `statement_timeout`) to the merge worker, where it is reported as the `validate_parts` step. The request keeps one index probe per nonempty part. Artists commit recovery still counts in the request (follow-up).
- Region map imports accept active graph genres with locally generated IDs (#716). The map lexicon uses the same lookup and exposes `itemId`.

- Share region map index validation with exporters so they can report date and lineage errors before import.

- The songs merge no longer stalls in `update_songs` on a large playlist table (#709): Postgres cannot scope the genre statement triggers on `grow_song` (catalogue, membership, playlist rel sync) to `genre_id`, so every song update joined its transition tables against all playlist rels (8 h worker timeout on staging, 31M songs). The merge sets `grow.song_genre_unchanged` around the steps before the publication, a trigger `WHEN` skips the three triggers under it, and the `grow_song` guard rejects a genre change while it is on (migration `0183`).
- Import run part uploads (songs, assignments, artists, region maps, deletions) no longer fail with a 500 when Django's debug cursor is active (`DEBUG=true`, as in the local dev seed): `COPY` runs on the underlying psycopg cursor, keeping the bounded chunk flush. Covered by a test in `tests/integration/artist/test_artist_import_runs.py`.
- `genres/tree/` and `tags/tree/` are documented as an array of root nodes (operation ids `v1_genres_tree_list`, `v1_tags_tree_list`), each node with `side`, `id`, `primaryParents` and `secondaryParents`; the tag schema no longer leaks from the genre one because `graph_snapshot` gives each wrapped action its own kwargs (#685). Covered by tests in `tests/unit/openapi/test_schema.py`, `tests/unit/genre_graph/test_snapshot.py` and `tests/integration/openapi/test_wire_responses.py`.
- `POST manual-playlists/` answered 500: `ManualPlaylistManager` now builds on the api-kit manager instead of the kit's polymorphic playlist manager (its `name` filter targeted joins the child table lacks, and made the duplicate check an `icontains`), and the viewset no longer passes an `actor` the model rejects (#682). Covered by tests in `tests/integration/playlist/test_manual_playlist.py`.
- Response properties that are always emitted are `required` in the OpenAPI schema (#681): `GrowAutoSchema` marks every serializer-generated field required in responses, and hand-declared `required=False` fields stay optional. `genre-playlists/tree/` rows use their own `GenrePlaylistTreeCriteria` component, since they omit the genre `summary`. The strict wire tests now also fail on a missing required key, and `tests/unit/openapi/test_schema.py` pins the remaining optional properties (`CONDITIONAL_RESPONSE_FIELDS`).
- OpenAPI contract now matches the real responses (grow#672, frontend#598). Nullable relations and fields are declared nullable; write endpoints document their detailed response; `genre-playlists/` responses and use dedicated components (`GenrePlaylist*`), and genre counts share `GenreCountsByScope`; artist `origin`, `image*`, `roles`, `secondaryTypes`, `youtubeVideo.unplayableReason` and `availability.reason` are typed, with enums `CriteriaSide`, `CriteriaScene`, `YoutubeUnplayableReason`, `ArtistOriginSourceEnum`. Artist nested components are renamed to `ArtistMembership`, `ArtistOrigin`, `ArtistLink`, `ArtistAlbum`, `CommonsImageRepresentation`. Strict tests (`tests/integration/openapi/test_wire_responses.py`) fail on any emitted key the schema does not declare, and two real responses are committed as fixtures parsed by the client contract test. `PlaylistSimple/DetailedSerializer` of `PlaylistViewSet` keep the previous genre summary mixin.
- Reparenting a genre removes its songs from the playlists of the ancestors it leaves by their effective genre (`membership_genre`), not the legacy `Track.genre` column (#801). Songs imported before #792 kept a stale column, and songs still under a lost ancestor through another graph parent were wrongly dropped from its playlist.

### Changed

- The genre graph fixture matrix no longer asks witness E06 for sectors that ignore song counts.
- CI: the `the-music-tree-grow-contracts` prerelease uses the shared build of `github-workflows` v7.2.0, which refuses a non-pax source distribution, and both contracts publications use its installability check; the release workflow pins move from v6.9.0 to v7.2.0 (#1064).
- The source distributions of the workspace packages (`the-music-tree-grow-contracts` included) use the pax tar format that PyPI will require: their build backend moves to `uv_build` 0.14.
- The Grow migrations are squashed into a two-migration baseline with the same schema and seeded data, so a new installation migrates much faster (#1010). `migrate` refuses a database that applied only part of the earlier chain: finish it with the previous version first (README "Prod data locally"). The tests of the replaced data transitions are removed.
- Guidance and shared-kit metadata now name grow as the only consumer of the kits.
- The scene-split rule comes from `the-music-tree-genre-graph` 0.18.0 instead of a copy in genre-kit (genre-kit pins `~=0.18.0`). Graph imports and restores refuse a scene split missing one of its scenes, and a graph merge keeps the target's scene (or takes the source's when it has none), refusing two different scenes. Curation error messages are unchanged (#1004).
- The seven `UPDATE OF user_id` triggers left on the kit track and playlist tables are kept and documented as kit-only private scoping, with tests that inventory them (BehindTheMusicTree/grow-the-music-tree-api#907). No behaviour change.
- Deploys drain imports and migrate under the host's pipeline lock (`scripts/deploy-migrate.py`, #908). A successful migration is always promoted, even if the branch moved meanwhile. A busy lock defers the deploy with a marker artifact, and `retry-deferred-deploy.yml` retries it when the marker is fresh and matches the last run. The 24-hour window counts from the chain's first deferral (`deferred_since`, carried by each retry), and a retry whose `retry_sha` moved deploys the branch head instead of failing. A failed phase terminates its Postgres backends under the lock (`terminate_backends`), and every Django connection sets `client_connection_check_interval=10s` (`CONNECTION_OPTIONS`, API, worker and perf settings). Covered by `tests/unit/test_deploy_migrate.py`, `tests/unit/test_database_settings.py`, `tests/unit/test_retry_deferred_deploy.py`, `tests/unit/test_deploy_workflow.py` and `tests/integration/deploy/`.
- The catalogue has no owner (BehindTheMusicTree/grow-the-music-tree-api#898): the `user` field is removed from the state of `Criteria`, `Artist`, `Album`, `CurationEntry`, `GenreEdgeRule`, `HistoryEntry` and `Play`, and `user_id IS NULL` is enforced on ten tables (migrations `0214`, `0215`, `0216`, `0217`). Imports keep their actor (`actor_id`). The API contract is unchanged; `reset_catalogue --include-user-data` now only covers plays and manual playlists.
- The catalogue owner columns are dropped (BehindTheMusicTree/grow-the-music-tree-api#901, migration `0218`): `user_id` leaves `grow_album`, `grow_artist`, `grow_criteria`, `grow_curation_entry`, `grow_genre_edge_rule`, `grow_history_entry`, `grow_play`, `grow_bulk_import_run` and `grow_import_attempt`, with their foreign keys, indexes and CHECK constraints. The kit tables keep theirs. The migration refuses to run while an import run or attempt still holds a non-NULL `user_id` (its actor is in `actor_id`). Its reverse restores the columns as NULL, appended at the end of each table, with the constraints and indexes of the previous state.
- Graph imports accept a curated historical derivation on a directed pair that also carries a classification or an expression (genre graph 0.15.0, BehindTheMusicTree/the-music-tree-genre-graph#420). The derivation stays historical: no playlist access, no song precedence, and the classification or expression keeps its own provenance. Readers older than 0.15.0 reject such pairs, so the reader upgrade ships before any writer publishes them (BehindTheMusicTree/grow-the-music-tree-api#889).
- The API Kit (`the-music-tree-api-kit` 0.12.9) and the Genre Kit (`the-music-tree-genre-kit` 0.82.0) are absorbed into the uv workspace as `packages/api-kit` and `packages/genre-kit`, replacing the git dependency on the genre kit; its `the-music-tree-genre-graph` dependency now resolves from PyPI 0.11.0 instead of the git subdirectory, with identical sources. No behavior change: both kit suites run in `scripts/check.sh test`, the genre kit against a throwaway PostgreSQL (#876).
- Gunicorn access logs now append `duration_seconds` to distinguish server request time from client latency.
- `GET /v1/genres/selection-counts/` without `artist` (scalar counts for one genre or Genreless) reads the projection too, so a large genre such as Jazz no longer times out in `query_timeout` (#844). Until the projection is built and ready, or while its fingerprint differs, it answers 503 `genre_selection_counts_unavailable` rather than zeros; the response shape is unchanged, and the artist-scoped path is unchanged.
- `GET /v1/genres/selection-counts/grouped/` without `artist` reads the exact counts maintained in the projection instead of grouping the song tables on every request, so its cost no longer grows with the catalogue (#827). Until the projection is built and ready, or while its definition fingerprint differs from the deployed code, it answers 503 `genre_selection_counts_unavailable` rather than zeros. Grouped counts with `artist` are unchanged, and the response shape is unchanged.
- The grouped genre counts roll their closure up in one SQL statement instead of loading every access row into Python on each request (#845). The response is unchanged.
- `GET /health/` reports `status: "degraded"` (still HTTP 200) when the cache check fails, and the cache check reports `error` instead of `warning`: since the `songs-list` throttle, non-admin song reads fail with 500 without Redis, so `healthy` was wrong during a Redis outage (seen on staging, infrastructure#415). The code stays 200 because deploy gates and container probes read it, and restarting or rolling back the API cannot fix Redis; monitors should alert on `status != "healthy"`. A failed database check still answers 503 `unhealthy`. The `warning` check value is gone from the schema and the generated client. Covered by `tests/test_health.py`.
- Non-admin callers share one `songs-list` budget (120/min) across `GET songs/` and `GET songs/selection/`, keyed by client address when anonymous, by user otherwise and by a separate key for the pipeline; a refused read answers 429 with `Retry-After` before it reads the graph. Admins are exempt, and detail and write actions are unchanged (#812). Covered by `tests/integration/track/song/test_list_throttle.py`.
- The Perf and dev seeds post the pinned Gold graph (`perf/fixtures/1_genre_graph.json.gz`, from staging) to `genres/graph/import-runs/` instead of converting the Gold genre trees, which are no longer pinned (#742). `tests/contract/test_gold_tree_contract.py` gives way to `test_gold_graph_contract.py`, which validates the pinned graph against the installed `the-music-tree-genre-graph` package.
- The whole test suite runs on PostgreSQL 16 started by testcontainers, replacing the in-memory SQLite database and the `postgres` marker (#712). `pytest-postgres` and `migration-check` are gone from CI: the `pytest / check` job (Ubuntu 24.04, with the PostgreSQL 16 client for `pg_dump`) runs everything, and `tests/integration/test_migrations.py` checks for missing migrations. `pytest-xdist` is available for `-n auto`. A write that changes no genre row still rotates the genre tree token on PostgreSQL (#743); two tests carry a strict `xfail` until it is fixed.
- Grow requires PostgreSQL at startup, uses genre kit v0.78.0, and no longer carries SQLite runtime fallbacks (#712). Historical migrations are unchanged.
- Use `Criteria.genre_graph_id` for the stable genre graph identity in Django (#717). The database column stays compatible with existing workers.

- CI follows the python-project-standards v6 contract: `ci.yml` replaces `validate.yml` with the checks `lint / check`, `migration-check`, `api-schema`, `pytest / check`, `pytest-postgres`, `coverage / coverage` and `Tests success`, and `bash scripts/check.sh [lint|test]` runs lint and tests locally; test jobs are skipped on documentation-only pull requests listed in `.github/pr-route.json`.
- `the-music-tree-genre-kit` is pinned to v0.75.0 (`the-music-tree-genre-graph` 0.9.0): a non-overview genre may carry `isUmbrella`, which the graph import already stores on every node, so the pipelines can retire the canonical tree export without resetting genre umbrellas. A genre flagged `isUmbrella` must now have at least one `classification` child, otherwise the graph is rejected.
- The genre graph import archive tables follow the snake_case naming of the other grow tables: migration `0181` renames `grow_genregraphimport` to `grow_genre_graph_import` and `grow_genregraphassignmentbackup` to `grow_genre_graph_assignment_backup` (#700). The catalogue benchmark schema contract follows; `tests/unit/model/test_table_names.py` no longer allows any default-named table.
- Migration `0182` renames the `historical_country` entity kind of `entity_additions` rows to `country` (a former state is a dated country, #586). Covered by `tests/unit/migration/test_entity_additions_country_kind.py`.
- The release workflows adopt `github-workflows` v6.9.0: `release-tag.yml` gains a `workflow_dispatch` recovery run (`release-commit`) that replays the validation of a release push GitHub created no run for, and its concurrency group keys on that commit.
- `AGENTS.md` states that a merge into `develop` changing the API client inputs publishes its `next` prerelease automatically, so agents report the published version instead of asking to publish it (#683).
- `Perf` runs on pull requests only: the develop push run, which replayed the tree its pull request had already measured, is gone, and `scripts/perf_ab.sh` now requires a base. Covered by tests in `tests/unit/ci/test_perf_route.py` and `tests/unit/perf/test_perf_ab.py`.
- Jobs that run on a runner declare a literal `timeout-minutes`, so a hung job is cancelled within a bound; no job or trigger changes.
- Import runs and attempts record the admin who committed them in a new `actor_id` column, not as a catalogue owner: the catalogue they write stays canonical (#898, step 1; the legacy `user_id` column is dropped in a later migration).

### Added

- `POST /v1/curation/genres/` declares a genre under a global genre as curation only, and `DELETE /v1/curation/genres/{itemId}/` cancels the declaration before an import creates it. The next graph import creates the genre under its `LOCAL:` id (BehindTheMusicTree/grow-the-music-tree-api#945).
- Genre detail responses expose `locations` (the genre's own origin and anchor places, with their sources) and `regions` (the region overviews it belongs to, flagged `isInherited` when inherited from its parents). The graph import accepts `locations` on nodes (genre graph 0.17.0); migration `0227` backfills regions from the current graph (BehindTheMusicTree/grow-the-music-tree-api#612).
- New `genre_origins` geohistory curation list (`item_id, place_id, reason`, one row per place), exported by `GET /v1/curation/export/` and editable through `curation/genre_origins/entries/`: the places where a genre was born, replacing its country of origin claims. An origin neither anchors the genre nor makes it regional. The pipelines export ingest is strict, so their `the-music-tree-grow-contracts` pin must be merged before the next pipeline run (BehindTheMusicTree/the-music-tree-pipelines#1113). Covered by `tests/integration/curation/test_curation_api.py`.
- A `genre_origins` write refuses an unknown place (400), and a second origin of a genre at the same place through an alias. The accepted places come from an optional `places.json` sent with the region map import (`places` contract); without it, writes pass and answer `placeCheck: unverified`. Write responses carry `placeCheck` (`known`, `pending_addition` for a place listed in `entity_additions` with a kind, or `unverified`), and a stored origin whose place is no longer accepted appears in curation review as `unknown_origin_place` (BehindTheMusicTree/grow-the-music-tree-api#969). Covered by `tests/integration/curation/test_genre_origins.py` and `packages/grow-contracts/tests/test_places.py`.
- Homonymous regional overviews can be told apart by their countries, for example `music of Basque Country (Spain)` and `(France, Spain)`: the graph import accepts the optional `place.countries` (genre graph 0.16.0), used after the place kind and before the enclosing place when an overview lies in at most three countries (#953).
- `POST /v1/genres/{uuid}/merge-overview/` merges a generated overview into one of the Wikidata overviews proposed by its `synthetic_overview_superseded` alert, and `GET .../merge-overview/preview/` counts what moves and names the curation rows that block it. Songs, essential songs, aliases, edges and children move at once, and the region map resolves the merged overview to its target until the next pipeline run. Region map imports store the alert's `candidateItemIds` (BehindTheMusicTree/the-music-tree-pipelines#537, #630).
- Curation review: publishing a genre graph (import, restore or node merge) reports `unexpected_root` (a node with no classification parent that is neither a declared global root nor World music) and `missing_root` (an expected root that is absent or has a parent) items; the graph is published all the same. An unchanged import publishes nothing, so existing mismatches appear from the next graph revision (BehindTheMusicTree/grow-the-music-tree-api#826).
- `@behindthemusictree/grow-api` exports `root-contract.json`, a versioned snapshot of the official roots of the reference tree generated from `GET /v1/genres/graph/roots/` by `packages/grow-api-client/release/root-contract.mjs`, which refuses a missing or invalid root (#840). Covered by `test/root-contract.test.mjs` and `test/pack.sh`.
- Public `GET /v1/genres/graph/roots/` lists the official roots of the reference tree by `tmtId`: the graph's global roots (`role: global`) and World music (`role: world`), with the official roots the tree lacks (`missingRoots`) and the other roots it has (`unexpectedRoots`) (#840).
- CI job `api-schema` fails when `openapi.yaml` breaks the contract of the last release and the client release plan does not announce a new major; removing a route, parameter or field counts, deprecated or not, while new response fields and enum values pass (#785, `tests/unit/test_openapi_breaking.py`, procedure in `CONTRIBUTING.md`).
- `/health/` reports the development version of a `develop` build (`19.0.0-dev.g<sha7>` ahead of the release plan, `<pyproject>+dev.g<sha7>` otherwise), and `main` builds keep the pyproject version. A release-version job on PRs to `main` fails unless `pyproject.toml`, `.github/api-client-release-plan.json` and the client package agree (#918).
- Place anchorings (`place_anchorings` list, #910): a curated genre anchor on any region map node. `POST` and `PATCH` return the resulting placement (`placeAnchorResolution`); `DELETE` returns 204 with no body; `GET /v1/curation/place-anchorings/resolution/?item_id=&place_id=` previews it before a write. A region map import reports the redundant and unknown anchors as review items. Curation writes (entries, edges) and region map publication share one lock: a web write waiting more than 3 s answers 503 `curation_busy` and records nothing.
- Region map imports accept optional geography source credits in both index formats without requiring changes to existing exports (#754).
- Reference genre merges take an `operation` (`merge` or `replace`, the `genre_merges` rule vocabulary) in `grow.genre_graph.service.merge_reference_genres`: `replace` hands the source's placement to the target, and an unknown value fails before any write (genre graph 0.14.0, tests `test_replace_hands_the_source_placement_to_the_target` and `test_merge_rejects_an_unknown_operation_without_writing`, BehindTheMusicTree/grow-the-music-tree-api#879)
- Reference graph import accepts an overview replacement in `retirements` (`target` a Wikidata QID, `provenance` with the Gold decision): the retired generated overview hands its children, song assignments, essential songs, genre aliases, curation rules and `tmtId` to the target in the same transaction, and its old `tmtId` redirects to it. The import refuses the decision when the curation read by the export has changed since, and answers a replay of the same decision with its receipt. Covered by `tests/integration/criteria/test_reference_graph.py` (lock ordering, export comparison, replay, second cycle).
- Operators can measure, build and verify exact genre and regional playback counts in parallel with the existing grouped endpoint, without changing its responses (#827).
- The grouped selection counts endpoint (`genres/selection-counts/grouped/`) reads global counts from the maintained buckets instead of scanning songs (#827). It answers 503 `genre_selection_counts_unavailable` until the projection is built and fresh; artist-scoped requests are unchanged.
- Browse the published tree, list catalogue or playable songs, and read matching counts by genre UUID without playlist IDs (#693). The new reads use active graph attributions and published scope closures; playback and playable counts use the viewer's country. The generated client exposes the new endpoints alongside the unchanged playlist API.
- Genre detail carries `isOverview` on the genre, its `parent` and each of its `children` (new `GenreRelative` schema), read from the reference graph node; a genre without a graph node is `false` (#796). Tests cover overview genres, parents and children, a genre created since the import, and assert that relatives' graph nodes are not loaded one query at a time.
- Reference genres carry a stable `tmtId` (`tmtg_` + 10 Crockford characters), minted from the graph identity by the import and kept across renames and `LOCAL:` → Wikidata replacements (migration 0197). It is read-only on criteria, genre and search payloads, and `GET genres/by-tmt-id/{tmt_id}/` resolves it, following the redirect of an absorbed id (BehindTheMusicTree/grow-the-music-tree-frontend#701).
- `GET library/songs/` accepts `playable_first=true`: the songs playable for the viewer come first, then the others, in both the genre panel and the artist list (cursor and numbered pages). The cursor records its part, so a cursor is valid only with the parameter it was issued with. Absent or `false` keeps the current order.
- Geohistory curation lists `entity_succession_removals` (`predecessor_entity_id, successor_entity_id, reason`, two distinct entity ids) and `historical_periods` (`period_entity_id, region_entity_id, reason`, the two must differ), and an optional `periodIds` on region map zones (BehindTheMusicTree/the-music-tree-pipelines#761): a living cultural region no longer inherits the succession of the state sharing its QID, and a former state is listed as a historical period under the zone. They join the curation export and the grow contracts 0.7.0 (unpublished); `entity_additions` documents that `cultural_region` replaces a Wikidata type. Covered by tests in `tests/integration/curation/test_curation_api.py` and `packages/grow-contracts/tests/test_region_map_index.py`.
- `entity_time_span_overrides` gains `is_open_ended` (#765): true removes the sourced end of the entity (no end, not a former state), so curation can drop a wrong end such as Mesoamerica's. It excludes an `end_year` (400 on `end_year`). The column is part of the curation export, its schema, `openapi.yaml` and the generated client; stored rows without it read as false. Pipelines must bump `the-music-tree-grow-contracts` to 0.7.0 before the next run. Covered by tests in `tests/integration/curation/test_curation_api.py`.
- `entity_time_span_overrides` gains `is_open_start` (pipelines#775): true removes the sourced start of the entity, so curation can drop an inherited start such as Béarn's 1620. It excludes a `start_year` (400 on `start_year`) and combines with `is_open_ended`. The column is part of the curation export, its schema, `openapi.yaml` and the generated client; stored rows without it read as false.
- `GET genres/<uuid>/` includes `ancestorEdges`, the unique direct parent-to-child genre links behind `ascendants`. Roots return an empty array, and the existing display parent and shortest distances are unchanged.
- `manage.py queue_status` prints one read-only JSON line (`schema` `grow-queue-status/1`) for operator diagnostics (#738): `generated_at`, `broker` (`queued`, the tasks waiting in the django-q Redis list, not those a worker already holds; `error`), `clusters` (one entry per live cluster: `id`, `host` and `status` (strings; `status` is django-q's English name whatever the locale), heartbeat `age_s`, `uptime_s`, `workers` count, `monitor` and `pusher` presence, internal queue sizes `task_q`/`done_q`, `null` when django-q cannot measure them, `reincarnations`), `clusters_unreadable` (reports signed with another `SECRET_KEY` or cluster name, or from another django-q version, so they do not read as absent clusters) and `clusters_error`. An empty queue or no running cluster reads `0` / `[]`; an unreachable Redis reads `null` (`clusters_unreadable` included) with the exception class name only, never its message. It reads no task payload or result, mutates nothing and exits 0 once the line is written. Covered by tests in `tests/integration/management/test_queue_status.py`.
- The import merge records what its SQL backend is doing and fails a stalled step early (#710): the progress reporter samples `pg_stat_activity` every 30 s into `ImportAttempt.sql_samples` (last 20, not exposed by the API), each step gets a `statement_timeout` budget calibrated from the last 5 succeeded attempts of the same kind and mode (`input_rows`, migration `0184`; no history, no budget), and an overrun fails the attempt with `StepBudgetExceeded: step=… rows=… budget=…s`; the last sample is logged on failure and when `reconcile()` recovers a killed worker. Covered by `tests/unit/bulk_import/test_step_budget.py` and `tests/integration/bulk_import/test_progress_postgres.py`.
- `the-music-tree-grow-contracts` prereleases `X.Y.Z.devN` are published to PyPI on every merge into `develop` that touches the package sources or its `pyproject.toml` (`Grow contracts prerelease`, environment `pypi-next`, trusted publisher to declare on PyPI), so staging pipelines can pin the registry instead of a git revision. The `lint / check` job (pre-commit hook) fails a change to an already released contracts version without a `project.version` bump (`scripts/contracts_release.py`). Covered by `tests/unit/test_contracts_release.py` (#706).
- `entity_additions` accepts `entity_kind` `country` (a former state, dated by its time span), ahead of the removal of `historical_country`; `the-music-tree-grow-contracts` 0.5.0. No migration: the choices live in the contract. Covered by a test in `tests/integration/curation/test_curation_api.py`.
- Geohistory curation list `entity_lineage_overrides` (`member_entity_id, head_entity_id, action, reason`, `action` is `add` or `remove`): curators add or drop members of a present-day country's lineage on the region map. It joins the curation export and the grow contracts 0.3.0 (unpublished). Covered by tests in `tests/integration/curation/test_curation_api.py`.
- Draft-07 Gold contracts may declare an OpenAPI `discriminator` on a `oneOf`; its `mapping` references are rewritten to the generated components, so clients get discriminated unions. Covered by tests in `tests/unit/openapi/test_schema.py`.
- Generate an npm package with TypeScript types and Zod validators for the grow API.
- Automatically build, verify and publish Grow API client prereleases to npm's `next` channel when client or OpenAPI changes pass CI on develop. Manual dispatch can still build or publish an approved tarball.
- Admins can request an artists-only Gold recovery from pipeline history after the songs merge has applied. The API verifies the source and tracks the artist merge independently of snapshot finalization, so a request can resume after a timeout.
- Public `GET /v1/genres/graph/revision/` returns the current graph revision, or null before publication, without loading the graph or its bindings.
- `manage.py reset_catalogue --confirm <db>` empties the catalogue (songs, artists, genres, playlists, graph, import state) in one `TRUNCATE` and keeps curation, users, run history and the curation history, so the next import starts from an empty base. It refuses while an import or pipeline run is active, or when user-owned data exists without `--include-user-data`; `--dry-run` lists the tables. Tests cover the wipe, the refusals and the table classification.

### Fixed

- Curation rule-set validation reads overview status from the reference graph's `isOverview` (contract 6) instead of a null node `state`, which genre kit 0.74 no longer leaves null: an overview classified under a graph overview no longer blocks `GET curation/export/` with `local_kind` (staging pipeline run 53eb1018 failed on it). Covered by tests in `tests/integration/curation/test_rule_set.py`.
- `GET curation/review/` reports `redirect_self_edge` instead of `redirect_conflict` when a merged item redirects one end of an edge rule onto the other.
- Curation history filtered by a renamed list now includes the edits recorded under its former names, and older edge edits are found and labelled by their parent, child or origin item.
- OpenAPI bounds integer response fields to their Postgres column range instead of int64: the schema is generated on SQLite, whose 64-bit ranges made the client type them as `bigint`. The test settings use a SQLite backend reporting Postgres ranges. The detailed genre's `essentialSongs` and `catalogue` are now typed.
- OpenAPI describes the unpaginated unaccepted genre roots response, the detailed genre returned by PUT, and the integer genre-only track counts. Use PUT for genre updates. PATCH now returns 405.
- Publish pending client changes after Test and Perf succeed on a later develop push if CI was interrupted on the original push.

- The genre tree import creates the Genreless and Tagless playlists when missing, and the song import fails with an explicit error instead of silently leaving genreless songs out of every playlist when the Genreless playlist is absent.

### Changed

- **Breaking (#623):** the genre graph is built to contract 6 (genre kit v0.74.0): graph nodes carry `isOverview: boolean` instead of `kind`, and `contractVersion` is 6. A reference graph stored under contract 5 must be re-imported. Covered by the reference graph integration tests.
- **Breaking:** the `region_map` import requires the `grow-contracts` 0.3.0 contract: regions are a union discriminated by `kind`, countries carry `startYear`/`endYear` and, for a head, its lineage `members` (a country without `members` is a former state), and `admin_unit`/`city` accept optional dates. The merge also checks dates, lineages and that `zoneIds` name only zones. Snapshots already stored keep being served through `LegacyRegionMap`; an index produced under 0.2.0 is now refused, so the production release waits for the pipelines bump (the-music-tree-pipelines#562, grow-the-music-tree-api#664). Covered by contract, unit and Postgres import tests. The npm client's `RegionMap` Zod schema changes accordingly.
- Perf skips the benchmark on develop pushes that change only allowlisted paths when Perf passed on the previous commit.

- OpenAPI 3.1 describes the genealogy, curation export, region map, tree and graph documents and the lines in staged NDJSON imports. The API schema check now fails on generation warnings.

- Async graph submissions persist the validated JSON directly, avoiding an extra encode and decode of the graph in the web worker.
- **Breaking (#623):** the canonical genre tree is now the `global` tree. `treeName` and the subgenre count keys are `global`, `SubgenreScope` is `global`, `ImportRun` kind `canonical_tree` is `global_tree` (stored runs migrated; `/imports/latest/` field `globalTree`), the curation lists `canonical_roots`, `canonical_parent_additions`, `canonical_genre_scene`, `canonical_genre_pop_side` and `forced_canonical_genres` are `global_*` (migrated), and the `region_map` genre `relation` `canonical` is `global` (`grow-contracts` 0.2.0). The reference-data sense of "canonical" (`user IS NULL`) is unchanged.
- **Breaking (#623):** genre edge rules are typed: `relation` is `classification|derivation|influence`, `action` is `assert|prohibit`, with `item_id` and `target_item_id` (the `exclude_other_parents` flag is gone; a prohibit replaces it). The `regional_memberships` and `genre_derivations` curation lists are folded into edges (migration `0169`, keeping their `decision_id`), and the seed `genre_edges.csv` has the new columns. Rule uniques exclude `user` (SQLite ignores `nulls_distinct=False`). `_drop_secondary_add_rule` is removed.
- **Breaking (#623):** the genre graph is built to contract 5 (genre kit v0.73.1: `globalRoots`, membership = `classification` to an overview). An admin secondary parent between global genres is now refused (400).
- Song import first load (~31M songs): new songs no longer derive their genre row by row on insert (the materialisation step sets it once assignments are published), assignments are published in chunks of 1M tracks, and the genre kit is bumped to v0.73.2, whose first-load publication no longer rereads its own target tables. Tests in `test_semantic_import_merge.py` and `test_song_assignment_publication.py`.
- Graph import reports `classification_cardinality` review items (a global genre with several parents, a regional genre with several global parents) instead of failing; the `exclusive_parent_regional` review reason is removed.

- Genre graph import: a genre missing from the export (a held `LOCAL:` genre) no longer fails the import with `Unmapped existing genre UUIDs`. It is kept, placed under its parent when that parent is in the graph (else as a non-accepted root), keeps its songs, and is reported to the curator as a `genre_not_in_graph` review item (migration `0167`) that disappears once the genre is gone. Tests in `test_reference_graph.py` and `test_genre_graph_import_run.py`.
- ci: the `OpenAPI` job of `validate.yml` is now `api-schema`, shown as `API schema check` (a stack-neutral name like `Migration check`). It is temporarily not required on `develop`, until BehindTheMusicTree/github-config requires `API schema check`. Refs BehindTheMusicTree/github-config#97.
- ci(perf): the required `Perf` check is now a scoped gate job over `Perf route` and the renamed heavy job `Perf run` (skipped for non-runtime PRs; a failed route fails the gate instead of running in full). The check name is unchanged. Refs BehindTheMusicTree/github-config#97.
- ci(coverage): coverage now goes through the shared `coverage` workflow (line threshold 85, Postgres tests included) and a `Tests success` gate aggregating `pytest` and `coverage`; the nightly `schedule` trigger of `validate.yml` is removed. Refs BehindTheMusicTree/github-config#97.
- ci: python-project-standards v8.0.1 and github-workflows v7.0.4 pins for the routing, lint, test and coverage jobs; a change behind a non-skipped tracked symlink runs every routed job.
- `GET library/songs/` is cursor-paginated by default: without `page`, pages follow `next` with a versioned cursor, in any `ordering` and with or without `genre`. Without `ordering` they now sort by pk (by title with `artist`) instead of `created_on`. The total is only counted with `with_total=true`, so a request that sends neither `page` nor `with_total=true` now gets `overallTotal: null`; requests with `page` keep numbered pages. `from` starts the first cursor page at that song (not with `cursor`; its `with_total=true` counts from that song and `next` drops it), a cursor is only valid with the `ordering` it was issued for, and `with_total` accepts only `true` or `false`. Covered by `tests/integration/track/song/` and `tests/unit/view/pagination/test_song_cursor.py`.

### Fixed

- Genre graph import: the first import (~16M assignments, ~5-5.5 h) no longer hits the django-q task timeout, raised from 4 h to 8 h (`retry` raised to match). The timeout is global, so import runs left merging are also only considered abandoned after 16 h (until then a leftover graph run still answers 409 to a new graph import).
- Curation writes that would orphan a held `LOCAL:` genre are refused (400): deleting or renaming its `canonical_parent_additions` or `canonical_roots` entry, or deleting or unparenting its `canonical_parent` edge, while the `Genre` row exists. The rule-set validation (export 409) also reports a declared `LOCAL:` addition with neither a canonical parent nor a `canonical_roots` entry (`local_addition_unplaced`). Tests in `test_curation_api.py` and `test_rule_set.py`.
- `GET library/songs/?artists_name=` no longer times out on a rare name (#619): a name matching at most 1,000 artists crediting at most 10,000 songs is resolved to those artists through the `folded_name` trigram index first, a broader one keeps the walk in page order. `artists_name` and `GET library/albums/?album_artist_name=` now match accent- and case-folded names, like artist search (`beyonce` finds `Beyoncé`). Covered by `tests/integration/track/song/test_filters.py`, `tests/integration/album/test_albums.py` and `perf/test_artists_name_plan.py`; two `artists_name` Perf scenarios await calibration.
- `GET library/songs/?artists_name=` lists a song once, and counts it once, when several of its artists match (genre kit v0.72.6, api-kit v0.12.5: `RelatedObjectCharFilter` filters through an `EXISTS` subquery instead of repeating rows across the many-to-many join). Covered by `tests/integration/track/song/test_filters.py`, on numbered and cursor pages.

### Deprecated

- On `GET library/songs/`: numbered pages (`page`), `pagination=cursor` (now without effect) and the cursors issued before the versioned format, still accepted until clients have moved to the default cursor.

### Removed

- **Breaking:** the `genre_alias_version` negotiation (closes #582). `GET curation/export/` and `GET curation/review/` always return the id-based alias format: `genre_alias` rows carry a required `target_item_id`, the `genre_alias_version` marker, the `overview_status_overrides` projection, the legacy alias columns, label-based alias resolution, the `alias_legacy_unmigrated` review reason, the `backfill_genre_alias_targets` command and the legacy alias report evidence are gone. `the-music-tree-grow-contracts` 0.2.0 matches; pipelines must be on a release that no longer sends the parameter. Migration 0166 fills the `target_item_id` of the five aliases that had none (it refuses any other alias without one) and deletes `alias_legacy_unmigrated` review items. Covered by `tests/unit/migration/test_genre_alias_target_ids.py` and `tests/integration/curation/test_genre_alias_targets.py`.

### Added

- Typed OpenAPI for the health, auth, playback, import-run and pipeline-run views and `PlayPostSerializer`, so the whole API now validates with 0 errors. Covered by `tests/unit/openapi/test_schema.py`.
- Pipeline run import progress: tree, graph, songs and artists import runs accept an `X-Pipeline-Run-Request` header linking them to a `running` pipeline run (migration 0164, `pipeline_run_request` on the run and its attempts, 400 unknown uuid, 409 run not running), and `GET pipeline/runs/latest/` returns `activeImport` (newest linked attempt, `bootstrap` for a graph import) and `typicalStageSeconds` (median per stage over the last 10 succeeded `full` runs). Covered by `tests/integration/import_run/test_pipeline_run_import_link.py` and `tests/unit/pipeline_run/test_typical_durations.py`.

- `importing_graph` pipeline run stage, reported after `importing_tree` so the genre graph import (bootstrap included) no longer shows as the tree import. Covered by `tests/integration/import_run/test_pipeline_run.py`.

- `the-music-tree-grow-contracts` package (`packages/grow-contracts`): the Gold import and curation resolutions JSON Schemas, the curation list columns, and a new generated `curation_export` schema for `GET curation/export/?genre_alias_version=2`, tested against a real export. It has its own release policy and PyPI publish jobs; nothing is published yet. `grow/schemas/` and `grow/curation/lists.py` moved into it and schema `$id`s changed to the new paths (#586).

- OpenAPI 3 contract through `drf-spectacular`: `GET /schema/` and the committed `openapi.yaml`, regenerated by `django-admin spectacular` and checked by the new CI job `API schema check` (stale file fails). Both authentication schemes are declared, the `HistoryAction` enum is named, and the 405 operations `AppModelViewSet` routes without implementing are left out. `/schema/` is public and generated once per process. Covered by `tests/unit/openapi/test_schema.py`. Operations are annotated domain by domain in follow-up PRs.

- Typed OpenAPI for tags, playlists and curation views: playlist tracks document the `from` parameter (no filterset params), curation lists use the real pagination envelope with `labels`, the curation export has a snake_case schema derived from the contracts `curation_export`, entries and edges have distinct operation ids, and alias targets document their 503. Enum names `GenreEdgeActionEnum` and `CurationListNameEnum` are pinned, and `CriteriaPlaylist` serializers type `name` as a string. Covered by `tests/unit/openapi/test_schema.py`.

- Genres domain in the OpenAPI contract: genre operations, the genre graph and song attributions, genealogy, the genre playlist `tracks` and `tree` actions and the import-run status helper now have typed requests and responses. Covered by `tests/unit/openapi/test_schema.py`.

- Library domain in the OpenAPI contract: songs, artists and albums, plus the import-run protocol shared by songs, artists and the region map (create 201 `{runId}`, NDJSON part uploads 200 `{count}`, commit 202 `{taskId}`; the song run declares `graphRevision`, `membershipRevision` and `expectedParts`). The song list documents its real envelope (`overallTotal`, `page`, `pageSize`, `totalPages`, nullable without `with_total`) and its `with_total` and `cursor` parameters. Covered by `tests/unit/openapi/test_schema.py`.

### Changed

- CI: pin `BehindTheMusicTree/github-workflows` reusable workflows and actions to v6.6.0 (from v4.5–v4.8 and v6.5.0) and drop the `release-tag.yml` `form: "event"` concurrency exemption, now recognized by the conformance check.
- Genre song lists accept `pagination=cursor` for UUID keyset pages. Existing clients also get keyset pages when they send `genre` and `with_total=false` without `page`, `ordering` or `from`. On numbered pages, `with_total=false` skips the total count. Covered by `tests/integration/track/song/test_list.py` and `tests/integration/criteria/test_reference_graph.py`.

### Fixed

- **Songs**: `library/songs/?from=<uuid>&withTotal=false` returned rows out of order (anchor computed on `created_on` while rows were sorted by pk); the default ordering is now decided once in `SongFilterSet`. Artist song pages with `withTotal=false` and no `ordering` now also sort by uuid instead of creation date. Covered by `tests/integration/track/song/test_filters.py`.
- Keep artist song browsing and playback compatible with existing numbered-page clients. Genre assignment responses retain `previous[].undoable=false` for those clients while the new frontend restores edits through the server's undo token.

- Paginated lists reject `page_size` of 0, below 1 or non-integer with 400 (`page_size=0` used to return the whole table unpaginated), cap it at `PAGINATION_PAGE_SIZE_MAX`, and no longer read the `pageSize` query alias (api-kit v0.12.4 via genre-kit v0.72.5). `openapi.yaml` now documents the real list envelope (`overallTotal`, `page`, `pageSize`, `totalPages`) instead of DRF's `count`. Covered by `tests/integration/artist/test_artists.py`
- `GET /v1/albums/{uuid}/` no longer answers 500: `AlbumDetailedSerializer` read fields the viewset does not annotate. Covered by `tests/integration/album/test_albums.py`.
- OpenAPI: `history`, the song, artist and genre `search`, artist `genre-counts`, genre `name-conflicts` and `link-suggestions` are documented as the bare arrays they return, not as paginated filtered lists; `PATCH /v1/library/songs/{uuid}/` is no longer dropped from the schema (the 405 filter now keeps a `partial_update` implemented without `update`). Covered by `tests/unit/openapi/`.
- Genre history docs: genres do record `updated` (an app-created genre adopted into curation); the API docs said they never did.
- `perf.yml` limits the `GITHUB_TOKEN` to `contents: read` for both jobs, closing the two CodeQL `actions/missing-workflow-permissions` alerts.

### Improved

- Song lists by genre, and every read of the reference graph metadata, no longer load the whole graph payload (6.5 MB): the contract version, export date and overview flag come from columns (genre kit v0.79.0). Tests cover the song-list query budget, the overview flags and migration `0178` reading the revision archive.
- Agent rule `curation-export` documents how to change the curation export format (coordinated grow-then-pipelines release; legacy projections need a removal condition and a follow-up issue). The legacy `genre_alias` export is marked for removal (#582).
- Docs: README, CONTRIBUTING and the code-review skill describe `Perf` routing (skipped for non-runtime PRs, `Perf route` not required), and the README states that `Perf` is required on `main` too.
- `Perf` is skipped for PRs that only change non-runtime files (docs, `*.md`, agent config, unrelated workflows): a `Perf route` job classifies the diff with `scripts/perf_route.py` and any unknown path, mixed diff or routing failure runs the full A/B. Covered by `tests/unit/ci/test_perf_route.py`.

- First reference graph publication (#562) publishes 31 M song assignments feasibly: songs without a genre are left out of the initial population, the kit publishes in chunks of 1 000 000 with per-step progress (also for song bulk imports), and the cutover transaction raises `work_mem` to 256 MB, `maintenance_work_mem` to 512 MB and `temp_file_limit` to 60 GB (the server's 1 GB cap would fail the sorts of ~16 M rows; the app role is superuser). Requires the genre kit v0.72.3. A Postgres test checks the three limits.

### Added

- Genre alias curations store stable Wikidata or local IDs. A versioned export, review catalogue and backfill support migration of existing aliases.

- Async reference graph import: `POST genres/graph/import-runs/` (same body as `PUT genres/graph/`) returns 202 `{taskId}`, status at `genres/graph/import/<taskId>/status/`, so a large import no longer hits the 503 `query_timeout`. New `unreached_genre` curation review reason (migration `0158`) and a `curation_resolutions` schema contract. Tests cover the run, the Postgres analyze subset and the contracts.

- Full pipeline runs can report stage timestamps and outcomes for the foreground and Wikidata chains, including WDQS retry details. Existing runners retain the same progress and heartbeat contract.

- `GET curation/<list>/entries/{uuid}/` and `GET curation/edges/{uuid}/` return one curation entry or genre edge (admin or `curator`), so a client can read a row before patching or deleting it. Tests cover 200, unknown UUID, unknown list and a UUID from another list.
- Curators can assign a geographic anchor to a language or ethnic group through `cultural_place_overrides`.

- Admin-created genres are adopted as local nodes (`wikidata_id` `LOCAL:<slug>`, a `canonical_parent_additions` row and a parent edge), so `PUT genres/graph/` no longer fails with `Unmapped existing genre UUIDs` on a genre without a `wikidata_id`. A regional or excluded genre, or a root without a parent, created in the admin now answers 400. Migration `0154` adopts the existing ones (a chain without an adoptable parent is skipped and logged; reverse is a no-op). A genre created during a pipeline run is absent from that run's curation export, so that run still answers 400. Tests cover the manager, the 400s and the migration.
- Synthetic catalogue generator for the catalogue benchmark (#511): `benchmarks/catalogue/synthetic/generate.sh` fills a migrated database from staging aggregates (`profile.json`, no row data) with the same skews (songs per artist, tracks per genre, 49% untagged, genre graph depth and lineage size), seeded and scalable by divisor. Tests (`GROW_SYNTHETIC_DATABASE_URL`) check determinism and the shape within 1.5x.
- Curation list `genre_derivations` (migration `0153`, header-only seed): `(item_id, origin_item_id)` pairs with decision provenance declare the graph's `derivation` relation (genre-kit contract 3), taking priority over Wikidata and MusicBrainz-derived ones. A `LOCAL:` end declared `overview` is a `local_kind` violation. Tests cover the CRUD round trip and the rule-set checks.
- Reference graph import binds by `wikidata_id`: an identity mapped to `null` that has no binding yet adopts the ownerless genre whose `wikidata_id` equals it (one query), so the pipeline can always send `null` and the legacy genre UUIDs stay stable. It refuses several genres for one `wikidata_id` and a genre already bound to another identity; no match still creates a new genre. The perf and dev seeds now send `null`. Tests cover bootstrap adoption, new node, ambiguity, ownership and a stable second import.
- `export_perf_catalogue --plan` management command (#511): prints, read-only and without `pg_dump`, the JSON plan the infrastructure catalogue export follows: schema hash, tables dumped with data (RETAIN, DERIVED), schema-only tables (EMPTY, REBUILD) and each projection's stamped fingerprint. It fails when the schema drifted from the reviewed inventory or a projection is not stamped with the deployed definition. The API image now ships the stdlib subset of `benchmarks/catalogue` it imports. Tests cover the plan, the command on Postgres and the image allowlist.
- Genre node merge through the graph (#529): `genre-alias-of` on a graph-backed genre merges the source node into the target in one graph revision (relations, display children, attributions and essential songs move, the source is retired and leaves the tree) and records a `genre_merges` curation rule (new list, header-only seed, migration `0150`). Merges of different kinds or that change canonical state answer 400. Genres without a graph keep the legacy alias path. The pipelines must adopt `genre_merges` for Gold not to resurrect the source. Tests cover the merge, restore, stale revision and the display-tree projection.
- `verify_song_membership` management command: set-based check that every song's membership genre matches its derived genre, scaling to the full catalogue. The inactive catalogue benchmark gains its approved preparation script and settings, retains the genre tree-version singleton, and bounds preparation by the manifest deadline (tests included).
- Structured regional graph decisions (#520): new curation lists `local_identities`, `regional_memberships`, `expression_styles` and `regional_anchorings` (header-only seeds), each carrying `decision_id`, `decision_source` and `reason`. Writes and the export (409) reject a reused `decision_id`, an undeclared or wrongly-kinded `LOCAL:` item and a cycle of `add` memberships; a membership contradicting the stored `add`/`prohibit` of the same pair is rejected. Deleting or renaming a local identity still referenced by graph entries is rejected. Tests cover each violation, the b13/r21/m15 witnesses, the seeds and migration `0148`.
- `library/songs/?artist=<uuid>&ordering=title|-albumYear` reads a keyset page from the new denormalized table `grow_artist_song` (migration `0146`), so its cost no longer grows with the artist's song count. Pages are chained by an opaque `cursor` in `next`; `count`, `page` and `totalPages` are null. The songs and artists merges and the song, album and credit ORM writes keep the table current. `manage.py rebuild_artist_song` builds it (`--check` reports drift). The endpoint answers 503 until it has been built; there is no fallback to the old query. Tests cover the endpoint, the keyset, the projection and the merges (Postgres-marked tests included), and `perf` gains two scenarios.
- `POST library/songs/assign-genre/undo/` `{undoToken}` restores what an assign-genre call overwrote (#505): each song's previous attributions with their provenance, and the previous `song_genre` curation rule or its absence. It answers 409 for the whole batch when any song's assignment changed since, and a token is single-use and only its creator can spend it. New table `grow_song_genre_undo` (migration `0145`); tests cover provenance restoration, rule restoration, the batch 409, token reuse and the legacy (no dataset) path.

### Deprecated

- `PUT genres/graph/` is deprecated in favour of `POST genres/graph/import-runs/`.

### Changed

- Reference graph imports and restores now require contract 4. Song filters support restricted, extended and expression-only coverage while accepting the existing query values. Deployment over an active graph requires a re-import to rebuild its access index.

- Catalogue benchmark bundle (#511): the whole genre graph (`the_music_tree_genre_kit_genregraph*`: datasets, revisions, evidence rationales, attributions) is now schema-only instead of retained, so graph payloads and curation justifications never leave production. Every graph table has a `dataset_id` foreign key, so no partial subset is possible; the projection now requires `grow_criteria.graph_node_id` to be NULL. Tests cover the Postgres projection refusing graph rows and a retained criterion pointing into the graph.

- Bumps `the-music-tree-genre-kit` to v0.70.0 (genre graph 0.4.0): the reference graph endpoint now accepts contract version 3 graphs, which carry the `derivation` relation. Contract 2 graphs stay valid. A test imports and reads back a contract 3 graph with a `derivation` relation.
- **Breaking for pipelines**: the `song_genre` curation list now carries `decision_id`, `decision_source` and `reason` (header `musicbrainz_recording_id, genre_item_id, decision_id, decision_source, reason`; migration `0152` backfills existing rows with a legacy provenance and is reversible). Admin assign-genre (unlink included) and genre alias merges write the exact `(decisionId, source, rationale)` triplet registered as graph evidence, so the Gold stage and the import agree and no longer hit "Conflicting evidence". The pipelines must mirror the new header (`curation/lists.py`) before the next run. An assign-genre undo token issued before this migration answers 409 (its stored rule lacks the new columns). Tests cover the rules written by assign-genre, the alias merge versus its receipt, the export columns and the migration both ways.
- `AGENTS.md` tells agents that `CURATION_API_KEY` and `PIPELINE_API_KEY` are server variables and that staging and prod calls go through `curate-grow` or `infrastructure/scripts/grow-api-call.sh`, so a key is never requested.
- **Breaking for app-kit, frontend and pipelines** (#528): accepted canonical roots are the graph list `canonical_roots` (key `item_id`, with `decision_id`, `decision_source` and `reason`) instead of `canonical_parent` edge rules without a parent, and the never-populated `canonical_boundaries` list is gone. Migration `0151` moves the 12 stored roots into the list (reversible) and adds the `genre_edge_rule_parent_required` constraint: an edge always has a parent. Adding a root over an item with a curated canonical parent or a regional rule is rejected (409). Each `GET curation/export/` served to the pipeline is now stored whole in `grow_curation_export` (purged 30 days before the applied export), replacing `CurationSyncState.exported_on`; a tree import needs an export at its exact `curationExportedOn`, and a regional graph import is rejected when its `canonicalRoots` differ from the `canonical_roots` of that export. Tests cover the list CRUD, the root/edge conflicts, the migration both ways and the export bookkeeping.
- Projection fingerprint (#511): `grow_song_search_state` and `grow_artist_song_state` gain a nullable `fingerprint` (migration `0149`), the sha256 of the definition (columns, projection SQL and the SQL routines it calls) that built the table. A full rebuild and a clean `rebuild_* --check` stamp it; the new `rebuild_song_search --if-stale` and `rebuild_artist_song --if-stale` skip a table built by the current definition. The catalogue benchmark harness retains these projections (new `DERIVED` set, pruned to retained songs and artists) instead of rebuilding them on every run. Tests cover the stamp, `--if-stale`, a redefined routine, and the restore pruning.
- Catalogue benchmark harness (#511): each hosted round now serves a `cp --reflink=always` clone of the side's once-restored, prepared data directory instead of reusing it, and the runtime probes reflink support before the restore and fails fast without it. Tests cover the clone helper (unsupported filesystem, running server, partial clone) and per-round clones; the `Catalogue benchmark harness` CI job runs the real clone on a btrfs loop mount.
- The API image installs `postgresql-client-16` from the PGDG apt repository instead of Debian's unversioned `postgresql-client` (15), whose `pg_dump` refuses the 16.x prod and staging servers (#511). The build fails unless `pg_dump` reports the `PG_MAJOR` build arg (16), so a server major bump must bump the client in the same change.
- Catalogue benchmark schema contract (#511): resynchronised with `develop` (graph attribution tables, `grow_artist_song*`, import/undo staging) and guarded by a Postgres test in the required `Pytest` job that prints the tsv diff on drift; UNLOGGED is tolerated for EMPTY tables only.
- `overview_status_overrides` is renamed `regional_overview_types` (column `status` -> `overview_type`, plus decision provenance). Migration `0148` renames the stored entries and review items with legacy provenance, and declares a `local_identities` overview for each legacy `LOCAL:` entry so it stays exportable; it leaves history snapshots untouched, as `0065` and `0102` did.
- Recalibrated the four provisional `Perf` SLOs from five sequential `workflow_dispatch` runs on develop (3x the slowest side's pooled p50, rounded up to 10 ms): `artist-songs` `-albumYear` 60 -> 110 ms and `title` 60 -> 130 ms, `genre-playlist-tracks` viewer FR coverage+subgenres 870 -> 340 ms and genre_only 70 -> 30 ms (README "Performance" lists the runs).
- Adopt the-music-tree-genre-kit v0.67.0, whose `graph_read_transaction` defers `GenreGraphDataset.payload` unless `with_payload=True`: `SongViewSet.list` uses it again (no payload decode per read, restoring the artist-songs list latency) and `ReferenceGraphView.get` opts in. Song genre selection follows the kit's `select_tracks(tracks, *, node=...)` signature.
- `Perf` on a PR no longer fails on an absolute SLO breach the base shares (`over SLO (base too)`): the same-runner A/B judges the PR and the SLO judges `develop`. Slowdowns, query increases, instability, a breach only the head has, and any breach on pushes or without a base still fail. The job timeout is 35 minutes, enough for the 8 rounds of a suspected regression. Tests in `tests/unit/perf/test_compare.py`.
- **Breaking:** `?artist` accepts only `artist`, `ordering` (`title` or `-albumYear`), `cursor`, `page_size` and `with_total`; combining it with other filters now returns 400, and `?page=` is replaced by `cursor`.
- **Breaking:** `assign-genre` returns `undoToken` and `previous` items drop `undoable`, since every case is now exactly undoable; the frontend must call the undo endpoint instead of re-assigning the previous genre.

- Adopt the-music-tree-genre-kit v0.65.0, which enforces one graph node per track and dataset (`UNIQUE(dataset_id, track_id)`): migration `0144` drops grow's own `grow_single_assignment_guard`, and the songs merge joins attributions on `dataset_id`. Migration 0022 of the kit fails, naming dataset and track, if a track holds several nodes in one dataset.
- **Breaking:** songs import runs must be reviewed: they carry `graph_revision`, `membership_revision` and `expected_parts` (`songs`, `assignments`), every imported song has exactly one assignment row, and committing an incomplete run returns 400. Runs without assignments (legacy pipelines) are refused with 400.
- Song genre membership comes from the `grow` dataset: the effective genre is materialized in `grow_song.genre_id` (`Song.membership_genre`), maintained by database triggers from dataset assignments, node state and criteria bindings; counts and buckets read it directly. Imports and writers no longer write the kit's `Track.genre`.
- Added `song_membership_drift()` to the catalogue verification, which compares the stored song genre with its Python-derived value, and tests for the node retirement, rebind, dataset, direct-write and concurrency paths of the song genre triggers.
- The Perf and dev seeds convert the pinned Gold trees into a reference graph and assignments (approximate, no polygenre, pinned `deathcore` exception).

### Fixed

- The deploy import drain no longer fails against the previous schema: it loads only columns that predate every migration, since it runs before migrations (test included).
- The first `genre_graph` publication no longer runs a quadratic `affected` query (genre kit v0.72.4).

- Import robustness: a `queued` import attempt with no live django-q cluster for 10 minutes now fails with "No import worker running" instead of staying queued (`progress.workerAbsentSince` shows the wait; migration `0161`), and the worker claims its attempt atomically so a late worker cannot merge an abandoned one. The merge session sets `client_connection_check_interval = '10s'` so a merge killed by django-q's timeout releases its advisory lock. Known residue: a task lost in Redis while the worker lives stays `queued`. Tests cover the absence rule, the claim, the timeout and the setting.

- Pipeline runs can report a terminal Geohistory ingestion failure with its stage and diagnostic after foreground work finishes.

- Reference graph publication updates song genres from the final assignments in one pass. Later revisions limit the update to affected songs. Merge revisions can be restored from their archives, and direct evidence writes follow the catalogue lock order.

- Genre node merges (#532 follow-up): `import_reference_graph`, and so a restore, now refuses a graph that still contains the source of a live `genre_merges` rule instead of silently reactivating it (`GraphValidationError`). Until the pipelines emit `genre_merges`, an admin merge therefore blocks the next nightly import; to undo a merge, delete the rule and restore (attributions are not moved back). A merge naming a `LOCAL:` item declared in neither a local identity nor an addition list is now an `undeclared_local` violation. Tests cover refused/accepted restore and import, a target without identity, the legacy path without dataset, and the rollback when the rule write fails. Deleting an addition entry, or renaming its key, is now rejected (400 on DELETE, 400 on PATCH) while a `genre_merges` rule or a graph edge still names its `LOCAL:` item; edges naming an undeclared `LOCAL:` item are covered too. Tests also cover merge chains (A→B→C) and an import whose graph is unchanged but names a merged source.
- `?artist=<uuid>&ordering=-albumYear` now orders songs with a year `DESC NULLS LAST`, matching `grow_artist_song_year_idx`. Postgres defaulted to `NULLS FIRST`, so each page read all the artist's songs with a year and sorted them instead of walking the index. Postgres-marked tests assert that the year and title pages are ordered index scans without a sort.
- Migration `0140` reverse now drops its triggers and functions with `IF EXISTS`, so a partial reverse can be re-run; the concurrent raw assignment test is renamed to say what it asserts (follow-ups of #507).
- The song genre fill and guard triggers skipped silently on a connection that never set `grow.membership_maintenance` (the setting is NULL, so `NOT (flag = 'on')` was NULL): migration `0143` redefines both functions with `COALESCE`.

### Removed

- The curation API and export drop `expression_styles`. Migration `0155` fails if the list still contains entries and converts local identities of kind `expression` to `genre`, preserving their IDs and provenance.
- Legacy (non reviewed) songs import runs.
- Drop the tracked `.agent-plans/.gitignore`: plans now live in the common git directory.

### Deprecated

- The export key `overview_status_overrides` (`item_id`, `status`, `reason`) is a projection of `regional_overview_types` kept until the pipelines read the new list (pipelines#436); a later PR removes it.

### CI

- Workflow `concurrency` groups follow the org convention (github-config#69): CI workflows (`validate`, `perf`, `catalogue-benchmark`, `agent-drift`) group by `head_ref || ref` and cancel superseded runs on pull requests only; `release-tag` runs once per pushed commit and is never cancelled.

## [18.0.1] - 2026-11-24

### Fixed

- Align workflow concurrency and organization conformance checks while preserving deployment queues.

## [18.0.0] - 2026-11-18

### Added

- New `overview_status_overrides` curation list (`item_id`, `status` = `current` | `historical`, `reason`, exported to the pipelines): marks a regional overview, Wikidata or generated `LOCAL:`, as current or historical when Gold cannot derive it. Deploy before the pipelines change that reads it. Tests in `test_curation_api.py`.
- Import the inactive catalogue benchmark harness from `infrastructure` into `benchmarks/catalogue/` with its tests and a non-required `Catalogue benchmark harness` CI job; nothing runs a benchmark yet.

### Changed

- Keep local agent plans and temporary files out of Git.

### Removed

- Remove the obsolete direct-song counter and its duplicate maintenance; public catalogue counts use the authoritative projection.

### Fixed

- Make the catalogue restore verifications finish on tables restored without statistics: they count violations instead of probing for a first row, which planned a nested-loop anti join that never completed at catalogue scale. A policy test guards the SQL.
- Derive direct song catalogue buckets from semantic assignments, including unassigned songs, with transactional projection maintenance and singular database membership enforcement. Revalidate persisted semantic import metadata at worker boundaries.
- Adopt genre-kit 0.64.0 (includes 0.63.2) to preserve singular assignments and archived evidence during retirement.
- Enforce at most one directly assigned genre per song in semantic uploads, publication, curation and restores; retain multiple evidence decisions for that genre and inherited semantic parents.
- Serialize staged uploads with commit and abandonment, and clean every staging stream atomically after success, failure or recovered publication. PostgreSQL thread tests cover uploads racing with commit, replacement and abandonment.
- Reject legacy song imports when a semantic reference graph is active, checking again under the publication gate so an upload cannot overwrite a graph activated while it was staged.
- Empty initial assignment snapshots remain restorable without changing songs added later.
- Retired genres return empty song lists; PostgreSQL search and performance tests preserve outermost snapshot transactions and isolated fixture data.
- Enforce separate data-query and snapshot transaction budgets without relaxing query limits, including latency A/B measurements with strict protocol checks and worst-run data-query counts.
- Use genre-kit 0.64.0 and API-kit 0.12.3 for shared snapshots, filtered detail lookups and object permissions.

### Changed

- Genre catalogue counts (`songsCount`, `catalogue`) now read the `grow_genre_catalogue_count` projection in the genre tree and the genre playlist summaries instead of the removed `direct_songs_count`. A genre without a bucket counts 0 and Genreless reads the NULL bucket. Run `manage.py verify_genre_catalogue_counts` against prod after migration 0115 and before deploying.

### Added

- Optional host workload admission for HTTP mutations, queued tasks, direct bulk merges and search rebuilds. Background work acquires its own lease; failed or interrupted work retains a receipt that blocks benchmarks until reconciled. Tests cover admission failure, worker signals and incomplete responses.

- Preview semantic song-assignment staging with reviewed graph/membership revisions, separate gzip NDJSON assignment parts and durable upload receipts. Commit rejects incomplete or lost staging data; assignment publication preserves locked sets, immutable evidence and history atomically. Semantic publication remains disabled pending the catalogue, playlist and search cutover.
- Draft semantic reference graph API with explicit genre UUID mappings, revision-checked song attributions and archived graph restoration; song lists use normalized graph membership, name/refinement filters, UUID cursors and consistent revision headers. Explicit retirement decisions remap or unassign removed concepts after archiving direct assignments; permanent semantic bindings preserve genre UUIDs through retirement and reactivation. Initial assignments can be restored from their archive with revision checks. Tests cover conflicting legacy assignments, duplicate labels, atomic rollback and 1,710-node imports. The catalogue, playlist, search and bulk-import cutover remains incomplete.

- Pipeline run stages `ingesting_discogs`, `building_gold`, `uploading_region_map` and `merging_region_map`, so the admin panel shows the Discogs dump ingestion, the Gold build and the region map import instead of folding them into a neighbouring step (migration `0128`; the runner in `infrastructure` reports them once this ships). `ingesting_wikidata` stays accepted for older runs. Test in `test_pipeline_run.py`.

### Documentation

- Agent guidance now allows enabling auto-merge while required CI checks are pending or failing, while preserving performance regression safeguards and blocking merges over failing optional checks.

## [17.0.0] - 2026-11-13

### Added

- grow now owns the Gold `artist` and `genealogy` JSON Schemas (`grow/schemas/`, `load_gold_schema(name)`), with `$id`s on grow's public path and grow's real limits (artist name, disambiguation and release-group title lengths, year bounds, link URL scheme). The genealogy import validates its document against the schema (`jsonschema` is now a runtime dependency), replacing the shallow `GenealogyDocumentSerializer`; the 400 body keeps its `nonFieldErrors` shape. Artists keep the fast per-row checks, and `tests/contract/test_gold_artist_contract.py` fails when the schema and the loader drift (sample covering every property, one violation per constraint, enums and limits against the models and settings).
- New `tradition_extra_places` curation list (`wikidata_id`, `entity_id`, `reason`, exported to the pipelines): further places a music tradition is listed on beside its anchor. `tradition_placement_overrides` is back to one row per tradition (a second row was refused with a 400, so the multi-row form of pipelines #407 never worked). Deploy before the pipelines change that reads it. Migration `0127`. Tests in `test_curation_api.py`.
- New `musicbrainz_free_genre_tags` curation list (`musicbrainz_tag_name`, `reason`, exported to the pipelines): MusicBrainz tags that are not official genres but are kept as genre tags, so Silver stops dropping them (pipelines #403). Migration `0126`. Test in `test_curation_api.py`.
- Generated `LOCAL:region-*` overviews are no longer deleted silently. The region map merge reads the run's own `synthesized_overview_alerts.json` (`{"alerts": [...]}`, never stored or served) and refuses an index with any key its schema does not declare, so a curation signal can no longer leak into `GET /v1/regions/map/`; it and replaces the `synthetic_overview_superseded`, `_orphaned` and `_renamed` review items; they carry only the `LOCAL:` id and `target_item_id`, so the review-item constraint gains a third case. A Wikidata resolutions report no longer wipes them. The new `synthetic_overview_resolutions` curation list (`item_id`, `action` replace|remove, `replacement_item_id`, `reason`) is exported to the pipelines to retire an overview. Migration `0125`. Tests in `test_region_map.py`, `test_wikidata_resolutions.py` and `test_synthetic_overview_resolutions_list.py`.
- An admin can reparent a Wikidata genre under an app-created genre. The app-created parent (and any app-created ancestors) is adopted as a curated `LOCAL:<slug>` grouping node: it gets a `canonical_parent_additions` entry and its own `canonical_parent` edge, so the move survives the nightly pipeline. Admin reparents of `LOCAL:` genres are now recorded as edge rules, a rename updates the addition's label, and deleting one repoints its children's edges. The rule set now flags a `LOCAL:` id used in an edge but declared in no addition list (export 409, and a 400 on the write). Tests in `test_edit_curation_rules.py`.
- CI job `Gold contract` (`pytest -m contract`, also run daily) checks grow's tree import against the pipelines' `genre_tree.schema.json`, fetched from the matching branch: the sample file covers every schema property, grow's required fields are required by the schema, and a batch of Gold files imports end to end. A schema change grow does not accept now fails there instead of on the next staging run.
- `POST genres/trees/import-runs/` imports the canonical and regional genre trees in one asynchronous run (body `{trees: [<Gold tree file>]}`, 202 `{taskId}`; poll `GET genres/trees/import/<taskId>/status/`), replacing the synchronous pipeline call that timed out on staging after 120 s. Both trees go through a single `import_criteria_trees` call, so a genre moved between trees keeps its pk and songs. A pipeline run records its curation export and one `ImportRun` per tree, atomically with the run. The synchronous `tree/import/` stays for admin use. The genre kit is bumped to 0.59.0 (set-based delete); genre deletes use batch hooks that reparent songs and refresh counts. Migration `0119`. Tests cover the contract (SQLite) and, on Postgres, a cross-tree move, a delete that reparents songs, and the owner-less path; the perf seed uses the new endpoint.
- Genres carry a Wikimedia Commons image (`image_url`, `image_page_url`, `image_author`, `image_license`, `image_license_url`) from the kit's `CommonsImage` mixin, written by the genre tree import (an `image` object on each node, cleared when absent) and returned as `image` (`url`, `pageUrl`, `author`, `license`, `licenseUrl`, or `null`) in `genres/<uuid>/overview/`. Migration `0120` adds the columns and the `grow_genre_image_complete` constraint. Tests cover the overview, the import (set, clear, invalid) and the database backstop.
- The `root` of a detailed genre now carries its `wikidata_id`, so clients can color a genre from its tree root (the genre detail panel fell back to gray without it). The shared minimum criteria serializer is unchanged, and the root's genre is loaded with the same query. Tests cover a genre root and a tag.

- Artists carry an origin place (`origin_name`, `origin_kind`, `origin_source`, `origin_wikidata_id`, `origin_longitude`, `origin_latitude`, `origin_region_id`), set by the artist import (an optional `origin` object on each artist, cleared when absent) and returned as `origin` in the detailed artist. The `artist_origin_complete` constraint requires name, kind and source together. Migration `0121`. Tests cover the import (set, update, clear, invalid parts) and the detail.
- Curation writes to `essential_songs` (POST/PATCH/DELETE on the entry endpoints) now apply to `Genre.essential_songs` immediately, in the same transaction, with their order: a `GenreEssentialSong` through model (same table, new `position` column, unique per genre) is written only by `GenreManager.set_essential_songs`, and the serializer returns songs by position. Essential-song history no longer counts toward the pending curation count, and a stale essential MBID still fails Gold. Migration `0124` backfills positions from the curation rules. Tests cover each write path, the migration, the pending count and (on Postgres) that an essential-songs POST holds the curation write lock.

### Changed

- **Breaking:** grow owns the Gold region map schemas (`region_map`, `hidden_regions`, `synthesized_overview_alerts` in `grow/schemas/`) and the region map import validates each file against its own schema (strict, no unknown keys), keeping only the cross-reference checks in code. A run must carry exactly `index.json`, `hidden_regions.json` and `synthesized_overview_alerts.json`; a run missing one, or an index with inline `hiddenRegions`, `boundaryStatus`, `drillable`, `files` or `synthesizedOverviewAlerts`, is refused. Needs the pipelines change that moves the alerts into their own file (pipelines #405) deployed first. Snapshots already stored keep being served (the attachable list still reads inline `hiddenRegions` from them). Tests in `test_region_map.py` and `test_gold_region_map_contract.py`.
- The Gold contract tests run in plain `pytest`: the `contract` marker and the separate `Gold contract` CI job are gone, since no test needs a network or a token any more.
- The README and AGENTS.md no longer link to the-music-tree-pipelines, which is now a private repository.
- Bumped the-music-tree-genre-kit to v0.61.0, which owns the Gold genre-tree JSON Schema. The `Gold contract` CI job reads it from the installed package instead of fetching it from the private pipelines repo, so `GOLD_SCHEMA_PATH` and the `PIPELINES_READ_TOKEN` secret are gone. The serializer-vs-schema required-fields test now lives in the genre kit.
- Bumped the-music-tree-genre-kit to v0.60.2 (and with it the-music-tree-api-kit to v0.12.2): 401 responses now carry a `WWW-Authenticate: Bearer` challenge, so anonymous public GETs are not mistaken for expired admin sessions.
- **Breaking:** `PUT genres/{uuid}/` with `parent: null` now makes a canonical genre a root, for Wikidata-backed genres too (it was a 400): the item's `canonical_parent` rule becomes a parentless one so the pipeline keeps it a root, the genre is locked, `isUnacceptedRoot` is cleared on any admin parent change, and `parent_changed` history is attributed to the admin. Regional and excluded genres still return 400. Tests in `test_edit_curation_rules.py`.
- `POST genres/trees/import-runs/` takes the Gold tree files as they are: `{trees: [<Gold file>]}`, each entry carrying its own `curationExportedOn` (pipeline only, all equal, popped like `tree/import/`) instead of one top-level `curationExportedOn`, which the pipeline never sent and made staging runs fail with `Unknown field`. A top-level key other than `trees`, and mixed exports, are 400. Tests cover the per-entry export, the rejections and the perf seed.
- `Artist` takes its image columns, constraint and output from api-kit's `CommonsImage` (no schema change, `makemigrations --check` stays empty), and the artist import part loader validates `image` with api-kit's `validate_commons_image`.
- The genre kit is bumped to 0.58.0, which adds `TrackPlaylistRel.genre` (kit migrations `0014`, the foreign key with brief locks, and `0015`, its index built `CONCURRENTLY`). Applying them on a large database is a deployment step.

### Improved

- The `Perf` gate measures with `jit=off`, like the app's connections (`grow/settings.py`). It ran with Postgres JIT on, so a larger parent graph (higher estimated cost on the tracks-count query) triggered a ~0.8 s JIT compilation that production never pays, failing the `genre-playlist-tracks` SLO.
- `GET genre-playlists/<uuid>/tracks/` (for example Mainstream Pop with `coverage=genre_and_subgenres&subgenres=regional`) no longer times out (503) on its `blocked` count. The count filters on the membership's own `genre_id` instead of probing the track table per member. Migration `0118` keeps the column in sync with database triggers (PostgreSQL and SQLite: fill on insert when null, follow `Track.genre` updates) and backfills existing rows in batches of 50 000 (non-atomic). The bulk import merge writes `genre_id` with the membership. Tested on the denormalization invariant and, in `perf/`, on the plan (no per-member track probe).

### Removed

- **Breaking:** `POST genres/{uuid}/set-root/`, replaced by `PUT` with `parent: null`.

### Fixed

- The catalogue migration concurrency tests no longer fail at random: autovacuum, which locks the small, constantly truncated tables, is switched off on them for the module, and the `could not obtain lock` assertions now name the writer's relations, so a lock held by anything else cannot pass for the expected failure.
- CI job `Gold contract` fetches the Gold schema from the now-private pipelines repo through the GitHub contents API with the `PIPELINES_READ_TOKEN` secret (fine-grained, Contents:read on `the-music-tree-pipelines`); the unauthenticated raw URL returned 404.
- A Google ID token minted for another OAuth client now gets a 401 with code `invalid_audience` instead of the generic `invalid_token`, so a client pointed at the wrong API is diagnosable. Signature, expiry and issuer are still verified. Tests in `test_google_id_token_auth.py`.
- **A redeploy no longer breaks a songs/artists import**: a worker killed after the merge committed (run 95 on staging) used to end `failed` with the run left uncleaned. Reconcile now queues a finalizing attempt (up to 3) that skips the merge and only cleans up; a run already cleaned counts as succeeded. The deploy workflow waits for running imports to drain (`manage.py wait_for_import_drain`, skipped with the `skip_import_drain` dispatch input). Tests cover reconcile, the drain command and the resumed attempt (SQLite and Postgres).
- The genre tree import keeps each node's `primaryParents` / `secondaryParents` again: with api-kit 0.12.0 every non-empty list was validated to `None`, so `grow_criteria_additional_primary_parents` stayed empty on staging and Music of Ireland showed 0 songs. The kits are bumped to genre-kit 0.60.1 (api-kit 0.12.1). A regional-tree import test checks the parent and both M2M links.
- `GET curation/history/` returned 500 once the `curation-bot` user had written an entry, because that user had no profile and the history serializer requires an actor pseudo. Migration `0123` seeds the bot with its profile (pseudo `curation-bot`), and the curator key now looks the bot up instead of creating it on first use. Tests cover the migration (idempotent, keeps an existing pseudo) and a curator write followed by an admin reading the history.
- A detailed artist's `origin.region_id` is `null` unless the latest region map index draws that region. The artist and region map imports run separately, so the id could name a region the map does not draw, and the `/map?region=` link opened a blank map. The check runs at read time (cached per index checksum), so the id comes back once a map that draws it is imported. Tests cover no snapshot, a region not drawn, and a newer snapshot that draws it.
- An artist's origin `kind` may be null (a MusicBrainz area without a type): the bulk import accepts `kind: null` and still rejects an empty string, and the `artist_origin_complete` constraint no longer requires a kind (migration `0122`). Pipelines must not export a null kind before this is deployed. Tests cover both import cases.
- The README and the `Perf` workflow say `Perf` is a required check on `develop` (it is, since 2026-11-07) and not yet on `main`; they still said it was optional everywhere.

### CI

- Pin the shared release workflows to the lag-tolerant github-workflows commit 79c1362, so tag creation tolerates GitHub read-after-write delays.

## [16.1.0] - 2026-11-10

### Changed

- `AGENTS.md` now states that perf investigations (request replay, `EXPLAIN (ANALYZE, BUFFERS)`) run read-only on the staging VPS rather than locally, since the local fixture does not reproduce prod-scale plans.
- The genre kit is bumped to 0.57.0, which adds the `tpr_playlist_position_idx` index on `TrackPlaylistRel` `(playlist_id, position, id)` (kit migration `0013`, built `CONCURRENTLY`), so the first page of a large genre playlist walks the index instead of sorting every member. Building it on a large database is a deployment step.
- The region map import accepts the hidden regions (attachable places kept out of the map, read only by `GET regions/map/attachable/`) as their own `hidden_regions.json` document, `{"regions": [{id, name, kind, parentId}]}`, instead of the index's `hiddenRegions`, which made up 37 % of the index that every map load downloads and validates. Both formats are accepted during the transition, never together. `RegionMapSnapshot.hidden_regions_checksum` (migration `0116`, null for the previous format) records the file; an unchanged snapshot needs both checksums to match, and files of replaced snapshots are purged. `RegionMapAttachableView` reads the file (or the index for a previous-format snapshot) and re-reads on a concurrent merge. Tested on both formats, the rejection of both at once and of unknown paths, a changed file under an identical index, and the purge, plus the attachable list. The pipelines release that produces the file requires this one to be deployed first.

### Fixed

- Reload songs under the source-write gate before managed updates and deletions, preventing stale instances from corrupting playlist membership and legacy catalogue deltas. Genre deletion transfers the actual source count instead of propagating a corrupted legacy bucket. Cover stale concurrent moves/deletes and corrupted-count deletion.

- `GET genre-playlists/<uuid>/tracks/` no longer times out (503) on the largest genres. Its cost followed playlist membership: every member probed `grow_song`, the region policy and the track genre, then the paginator repeated it all in a COUNT. Genre playlists hold only playable songs, so the PLAYABLE probe is dropped and the region filter is a top-level `NOT EXISTS` over the new partial index `grow_song_restricted_idx` (migration `0117`, built `CONCURRENTLY`; about 0.4 % of songs), and the total comes from the membership buckets minus the blocked restricted members, in one query (row-level count only with `artist` or `from`). On staging, Rock page 1 with the ordered membership index is about 30 ms instead of a timeout; that index is owned by the genre-kit and must land there first. Tested on the writer invariant (create, `update_instance`), bucket count against the exact count over coverage, subgenre scope and country, the query budget and the plan (no `grow_song` scan, no hashed subplan); the provisional SLOs are recalibrated.
- The `Perf` A/B gate no longer flags a side `unstable` for one odd round (#440). With four rounds or more, `perf/compare.py` requires each group of a gap to hold at least `MIN_SPLIT_ROUNDS` (2) rounds, since a lone round does not move the pooled median; with two rounds a gap stays suspect, so `scripts/perf_ab.sh` still measures two more before the verdict. Tested on the false positive of run 42798826743 (24 / 16 / 26 / 23 ms), a repeated split and the two-round case.
- The `Perf` A/B gate no longer fails on runner drift shared by base and head. `perf/compare.py` now judges `slower` on the median of the head/base ratios of paired rounds, estimates each round's drift within a side (median over scenarios) and removes it before the `unstable` test, and flags a side only when its rounds split into two groups (a gap above `RATIO` and `FLOOR_MS`) instead of by max/min range, so the 4-round retry no longer widens it. The summary lists the drift per round. Result files must be named `<side>-<round>.json`. Tested on a shared step, a one-sided plan flip, a uniform head slowdown and round ordering; replayed on the incident's artifacts and the negative control.

### Changed

- Removed the graphify `merge=graphify` git attribute, which pointed at a machine-specific merge driver; the global agent-config freshness hook keeps the graph fresh.
- Removed the per-repo graphify `hook-guard` in `.claude/settings.json`; the global agent-config freshness hook replaces it.

### Added

- The region map import accepts the lean index the pipelines are moving to: `boundaryStatus` and `mainBbox` are optional (a region with no boundary is one whose `bbox` and `centroid` are both null; a stated `boundaryStatus` must still agree), and the genres' `rule` and `drillable` are not read. Tested on both formats.

- Add a sparse database-maintained shadow projection of canonical song catalogue counts, including genreless and unplayable songs. Maintain both Song/Track halves across ORM and SQL writes, rollback and truncation; independently compare it and the legacy counters with `verify_genre_catalogue_counts`, with explicit atomic repair.

- Deployment: migration `0115` (catalogue projection) takes exclusive locks on the song and track tables and backfills in one transaction, about 97 s with a warm cache and about 29 minutes with a cold one; it fails fast with NOWAIT when a writer holds a lock, so it can be retried. Warm the join first and run `verify_genre_catalogue_counts` afterwards (`docs/operations/catalogue-projection.md`, "Migration locks"). Migration `0117` builds its index `CONCURRENTLY`.

- `entity_additions` accepts `entity_kind` `historical_country`: a curated item (a civilization such as Ancient Egypt, a colony such as Acadia) becomes a drawn former state on the region map, outlined by the pipeline's pinned historical source and replacing its Wikidata type. No migration: the choices live in code. Must be deployed before such a row is curated. Test in `tests/integration/curation/test_curation_api.py`.
- The detailed artist (`GET /artists/<id>/`) now returns `playable_tracks_count`, the number of its songs with a genre and a playable YouTube video, so clients can enable or disable Play without loading the tracklist. Covered by an artist detail test.

- Read the genre playlist summaries' graph, catalogue counts and membership buckets in one statement snapshot, reusing the graph rows while the genre tree version is unchanged. Genre playlist list/detail drop one query each (budgets lowered). Tested on cached-read invalidation after a count change.

- `entity_additions` accepts `entity_kind` `admin_unit`: a curated item (a former region such as Alsace or Bourgogne) becomes a drawn administrative unit on the region map, replacing its Wikidata type. No migration: the choices live in code. Must be deployed before such a row is curated.

- Benchmark genre and tag detail on pinned fixtures across repeated, alternating, cleared-cache and post-write requests, asserting successful responses before recording timings. Detail ceilings await stable CI self-comparisons.

### Removed

- Stray `CHANGELOG.md-e` backup file committed by mistake in #434.

## [16.0.0] - 2026-11-09

### CI

- The `Perf` job (now `.github/workflows/perf.yml`) compares each PR with its base on the same runner: `scripts/perf_ab.sh` runs `perf/` on base and head in turn, each on its own seeded database, and `perf/compare.py` fails a scenario more than 1.3x and 5 ms slower than the base, or running more queries, after two more rounds of confirmation. The absolute SLOs are judged on the median pooled over all runs, so one noisy run no longer fails the job. The comparison table is in the job summary. The `perf-regression-accepted` label accepts a deliberate slowdown, never an SLO breach. Query budgets are now exact, so a gain must lower them. Made so #415's 13 ms → 137 ms `artist-genre-counts` regression (under its 150 ms SLO, and the job was not required) can't merge unnoticed again. Tests in `tests/unit/perf/test_compare.py`.
- `perf/compare.py` keeps each round's p50 and fails a side whose round p50s differ by more than `RATIO` and `FLOOR_MS` (`unstable base` / `unstable head`), instead of judging a pooled median that no request took. The summary shows each round's p50. Tested.

### Removed

- Curation: `curation/export/` no longer projects the five legacy edge lists (`canonical_parent`, `accepted_canonical_roots`, `regional_genre_parent`, `regional_overviews`, `secondary_parents`); the pipelines read the `edges` rows. Tested on the export's keys.

### Added

- Validate regions without a boundary using `boundaryStatus: missing` and null coordinates, preserving their genres and compatibility with existing indexes.

- Curation: two new review item reasons, `invalid_rule` (the pipeline dropped a rule that contradicts Wikidata) and `exclusive_parent_regional` (a `canonical_parent` with `exclude_other_parents` whose item ends up regional: use `forced_canonical_genres`). Migration `0113`.

- Curation: `grow/curation/rule_set.py` (`find_rule_set_violations`) checks the rule set as a whole: exclusivity, precedence cycles, pop child, scene split, umbrella leaf, plus two new invariants — an accepted canonical root can't also have a regional rule, and an edge can't place an item a pruning list excludes. Edge writes (manager, so `curation/edges/`) and entry writes reject a violation they would add; `import_curation_csvs` fails on any stored violation; `curation/export/` answers **409** with the offending rows rather than export an invalid set. Tested on each invariant, the write paths and the export.

- `scripts/rehearse-migration.sh` applies pending migrations to a disposable copy of the latest prod backup and reports duration, WAL, temp files, lock waits and an optional verification command, then removes the copy. See `docs/operations/migration-rehearsal.md`.

- Curation: the five edge lists (`canonical_parent`, `accepted_canonical_roots`, `regional_genre_parent`, `regional_overviews`, `secondary_parents`) become one `GenreEdgeRule` table (`curation/edges/` endpoints, `genre_edges.csv` seed) with database constraints (one primary parent per item and axis, one rule per pair, roots only canonical, no self edge). Migration `0112` moves the data both ways and refuses conflicting rules. `curation/export/` adds `edges` (the five legacy lists it first kept alongside are removed in this release, see Removed); resolutions and review items designate a rule by `rule_id` or by the legacy `(list, key)`. Tested at the constraint, manager, endpoint, export-parity and migration levels.

- Measure nine region index/lexicon latency scenarios on pinned data, including gzip and conditional requests, with relative regression and stability gates while absolute ceilings await CI calibration.

- Guard region-map index and genre lexicon database query counts for cold, warm and conditional requests at two dataset sizes, including index encoding variants. Pin the 849-region staging index for repeatable performance seeding, with checksum validation and stale-database detection.

- Curation : nouvelles listes de qualification culturelle et d’appartenance culturelle ; appartenance administrative automatique et transitivité gérées par le pipeline.

### Improved

- Revalidate region genre lexicons before loading or serializing their payload, with validators tied to the snapshot and genre tree version.

- Remove unused genre summaries from tree responses, retaining overview and paginated genre details. Version the tree cache and guard serialized bytes per node on the pinned canonical tree.

- Calibrate absolute latency SLOs to 3× the slowest pooled CI median from five stable self-comparisons, instead of a laptop baseline. Artist genre counts now have a 30 ms ceiling instead of 150 ms; the same-runner A/B thresholds remain unchanged. Calibration links and rounding are documented in README.

- The `Perf` A/B gate vacuums and analyzes each database before every measured round. Rolled-back reparenting grows physical tables despite restoring the data; stale row estimates then crossed PostgreSQL’s JIT threshold and added 49–66 ms of compilation per query in later rounds, falsely flagging unchanged code.

- The `Perf` A/B gate vacuums each seeded database (`VACUUM (FREEZE, ANALYZE)`) before the interleaved rounds. Calibration runs of develop against itself failed 2 times out of 4: the first measured round, which also seeded the database, ran 20-60% slower than the following ones on every search scenario (head round 1 at 16 ms against 11 ms on `genre-search?q=music of the andes`), and a whole `genre-playlist-tracks` round ran at 140 ms against 61 ms.
- The song and artist import merges and the genre tree import now `ANALYZE` every table they write before committing, so the planner sees the new row counts at once instead of after autoanalyze. On the perf dataset, `genre-playlist-tracks` took 1170 ms right after an import and 178 ms once analyzed. The perf seed fails when an imported table has no statistics, and a unit test checks each merge's analyzed tables against the tables its SQL writes.

- `GET /v1/artists/<id>/genre-counts/` no longer reloads and walks the whole genre graph per request: the primary genre graph is cached per process and keyed by the genre tree version token, and only the artist's genres and their primary ancestors are projected (about 2.5x faster on the prod Gold dataset, back under its 150 ms perf SLO). The genre tree's artist filter and song genre filtering reuse the same cached graph. Tested, including reload after a tree write.

## [15.2.0] - 2026-11-07

### CI

- Automate stable release tags from the application version and changelog.

### Added

- `GET genres/search/` hits carry a nullable `wikidataId`, so a client can match them with the Wikidata ids of the region map index. The cache key includes a payload-shape version, so results cached without the field are no longer served. Tests in `test_genre_search.py`.

- Region map import accepts the pipeline's optional `hiddenRegions` (subdivisions kept out of the map): ids must be unique, not also drawn, and their `parentId` must be a drawn or hidden region or `world`. `GET /v1/regions/map/attachable/` lists drawn and hidden regions, so a tradition can be attached to a subdivision that has no genre yet. New `federated_state_overrides` curation list (`add`/`remove`) corrects which administrative units the map always draws. Deploy after the frontend and before the pipelines. Tested.

- Expose distinct catalogue and actual playlist membership summaries for exact genres and canonical/regional/all primary descendants, including artist exploration. Playback and anchors apply the same selection before country availability and pagination.
- Maintain actual genre-playlist membership buckets with database triggers for raw SQL and bulk imports, with an independent `verify_genre_membership_counts` command and explicit atomic `--repair`. Cover ownership, genre changes, deletion, rollback and concurrent writes.

- `GET genres/search/?q=&limit=&tree_name=` is a public ranked typeahead over canonical and regional genres, regional overviews included: exact, then prefix, then fuzzy matches (accent-folded, typo-tolerant), ties broken by similarity then playlist views. Each hit carries `uuid`, `name`, `treeName`, `genrePlaylistUuid`, `isUmbrella`, its `root` and `viewsCount`; genres under an unaccepted root are left out. Backed by a generated, trigram-indexed `Criteria.folded_name` (migration `0106`, which also raises the planner cost of the pg_trgm word-similarity operators so the index is used on this table size); throttled by the new `genre-search` scope (120/min); cached under a key that includes the genre tree version token, so any genre write invalidates it. Tests in `test_genre_search.py`, a query budget in `test_query_budgets.py` and latency SLOs for genre and artist search in `perf/test_latency_slo.py`. Needs `the-music-tree-genre-kit` with the `bulk_create_mti` generated-field fix (unreleased at the time of writing).
- `GET regions/map/genres/` (public) lists the genres the latest region map index refers to by Wikidata id (a region's genres and its overviews), one row each: `wikidataId`, `uuid`, `name`, `treeName`, `genrePlaylistUuid`, `isUmbrella`, `viewsCount`. It lets a client search overviews and regional genres in memory instead of fetching names region by region; ids with no genre, user genres and genres under an unaccepted root are left out. One query, cached under a key made of the snapshot checksum and the genre tree version token, so any genre write invalidates it; 404 before the first region map import. Tests in `test_region_map.py`.
- `POST genres/{uuid}/set-root/` (admin) makes a canonical genre a root: it detaches the parent, replaces the item's `canonical_parent` rule with an `accepted_canonical_roots` rule so the pipeline keeps it a root, locks the genre and records `parent_changed` history. Already-root, regional and excluded genres return 400; `PUT` with `parent: null` is still rejected for Wikidata-backed genres. Tests in `test_edit_curation_rules.py`.

### Fixed

- Bound playlist-track hydration to the selected page and materialize genre selection once on PostgreSQL, restoring the four-query playback budget and the 150 ms median latency target on the pinned fixture.

- Reparenting an accepted canonical root (made a root by `set-root/` or accepted from the unaccepted roots) now drops the item's `accepted_canonical_roots` rule along with writing its `canonical_parent` rule; keeping both made the pipeline's regional classification fail. Tests in `test_edit_curation_rules.py`.

- Avoid loading every song and descendant in genre and tag detail, update and curation responses; serialization loads related data in a constant number of queries.

- Song and artist imports no longer maintain the song search projection while it is unbuilt; grow queues one bulk build (`song-search-build` task, its own timeout) after the import instead, so a first full sync fits the task timeout. The merges take a ROW EXCLUSIVE lock on `grow_song_search` before reading `ready`, which serializes them with the rebuild; `rebuild_song_search(only_if_not_ready=True)` makes duplicate queued builds no-ops. Tests in the song and artist import run tests and `test_song_search.py`.
- Qualify search normalization dependencies so PostgreSQL can restore generated artist columns with an empty search path.

### Added

- Add the `place_relation_overrides` curation list for explicit spatial relation decisions, exported for geohistory.

- The region-map import rejects an index whose `cityIds` name a region that is not in it, like `childIds` and `zoneIds`, so a city click never drills nowhere. Test in `tests/integration/region_map/test_region_map.py`.
- Persist selected-video regional policies and expose trusted-country playback availability, filtering playlists and search before pagination. Add a no-store playback context endpoint and preserve curated video choices during pipeline imports.

- `entity_additions` accepts `entity_kind` `city`: a curated item that becomes a point on the region map under its administrative unit, for cities claimed by a genre. Must ship before any city curation. Test in `tests/integration/curation/test_curation_api.py`.
- Durable per-attempt progress for staged songs, artists and region-map imports, with independent heartbeats, SQL wait diagnostics and atomic commit receipts to prevent replay after worker loss. Authenticated status callers receive the additive `progress` contract; rollback, commit/cleanup failures and PostgreSQL concurrency are covered by tests.

- `entity_additions` accepts an optional `entity_kind` (`cultural_region` or `macro_region`; blank keeps the item undrawn, as before): a curated item can become a map zone whose footprint comes from `entity_membership_overrides`. Entries stored before the column existed export a blank `entity_kind`, so no migration is needed. Merge with the matching pipelines change. Tests in `tests/integration/curation/test_curation_api.py`.
- `genre-playlists/tree/` rows carry `songsCount`: every canonical song in the genre's primary subtree, playable or not (`tracksCount` stays playable-only). Stored as `CriteriaPlaylist.direct_songs_count`, maintained by deltas on song create/delete/genre change, genre delete and the bulk import merge (new `update_direct_songs_count` step), and folded into subtree counts at read time. Migration `0093` adds it and `0094` backfills it from one grouped count over the songs (about 31M in prod), in its own transaction so the tree keeps serving: only writes to the playlists wait for the count. Run `manage.py recount_direct_songs_count` once after the deploy switches over, to count the songs the previous release imported while `0094` ran. Tests in `tests/integration/criteria/playlist/test_genre_playlist_songs_count.py` and the Postgres merge tests.
- Pipeline songs and artists merges store their per-step timings (`[{label, rowcount, ms}]`) on the recorded `ImportRun` (`step_timings`, migration `0096`), so merge cost can be compared across runs with one query instead of reading the worker's logs before they rotate. Covered by the merges' `test_pipeline_commit_recorded_and_admin_not`.
- Songs import parts accept an optional `recording_count`: how many MusicBrainz recordings the pipeline grouped into the song (live versions, remasters, compilation copies). It is a positive integer; anything else rejects the part with 400. The merge stores it on `Song.recording_count`, null when it is not sent, and a change to it alone marks the song changed. It is the popularity signal for the coming song search and is not serialized yet. Migration `0098` adds the nullable column to `grow_song` and to the staging table (no table rewrite; on Postgres the non-negative check is added `NOT VALID` and then validated, so the scan of `grow_song` blocks neither reads nor writes, and an interrupted migrate can be re-run). This release must ship before the pipelines start sending the field. Covered by `test_recording_count_imported_updated_and_nullable` and `test_delta_run_changing_only_recording_count_updates_that_song`, plus cases in `test_single_change_of_each_kind_is_the_only_one_carried` and `test_invalid_part_then_400_and_nothing_staged`.
- Public ranked song search, `GET library/songs/search/?q=&limit=&genre=any|with|without&playable=`: every query word must prefix-match the song's title or credited artist names, in any order. Accents, case and punctuation are folded. Results put exact titles first, then title prefixes, then a static rank (genre, then playable, then capped log-scaled recording count and YouTube views). They are cached until the next song, artist or genre write (deletes included), and throttled to 120/min per client. It reads the new `grow_song_search` projection (migration `0099`, GIN on a `simple` tsvector). The projection is kept in sync by new songs-merge steps (`upsert_song_search`, `delete_song_search`), by the artists merge's `renamed_artist` step, and by the song and genre ORM writes. **After deploying, run `manage.py rebuild_song_search` once**: search answers 503 `search_unavailable` until then. Song, artist and genre writes, imports included, wait for a rebuild, so run it outside the nightly pipeline window. `--check` reports drift. Song detail and `PATCH` responses add `firstReleaseYear` and `essentialGenres`; the list is unchanged. New perf SLOs on the 8.8k-song fixture. Tests in `tests/integration/track/song/test_song_search.py` and the Postgres merge tests.

### Changed

- Bump `the-music-tree-genre-kit` to v0.56.1 (from v0.53.0): `bulk_create_mti` skips generated fields, which the genre search column needs.

- **Breaking** curation lists renamed to match the genre taxonomy: `umbrella_genres` → `umbrella_stylistic_genres` and `non_stylistic_genres` → `umbrella_non_stylistic_genres` (migration 0102 renames existing entries and review items; reversible). Merge together with the-music-tree-pipelines and grow-the-music-tree-frontend
- **Breaking**: the curation list `canonical_overrides` is renamed `forced_canonical_genres` (migration `0100` moves its rules and review items). `curation/export/` and `curation/<list>/entries/` use the new name. The seed CSVs and `import_curation_csvs` drop the `manual_` prefix (`<list_name>.csv`). Merge with the matching pipelines and frontend changes.
- Genre parent curation follows the pipeline's three parent axes: `main_parent` splits into `canonical_parent` (0 or 1 canonical parent) and `regional_genre_parent` (0 or 1 regional genre parent, the others secondary), `regional_overrides` becomes `regional_overviews`, keyed by item and overview so an item can take several `music of <place>` overviews, and the new `canonical_overrides` keeps a genre canonical although a parent is regional. Migration `0097` moves the existing rows and their review items: the 23 `main_parent` rows whose parent was a regional genre on staging go to `regional_genre_parent`, every other one to `canonical_parent`. Requires genre-kit 0.54.0 (`crossTreeSecondaryParents` on tree import). Tests in `tests/unit/migration/test_three_parent_axes_curation_lists.py`.
- On delta runs, the songs merge now checks for artist changes only on the tracks in the import run, instead of grouping every track's artists. On a 30k-row delta on staging, the `changed_song` step drops from 289 s to 19 s, with identical output. Full runs keep the unfiltered query: on 32M songs, the filter made the step slower (580 s became 720 s, and 1,216 s with `work_mem` at 256 MB). Covered by `test_delta_run_compares_artists_of_its_own_tracks_only`.
- The songs merge re-syncs track artists only for songs whose artist can have changed: a track whose one artist already has the staged MBID is skipped, since the MBID is unique and the re-sync would write the same artist. On staging run 68 (212k songs, no artist change), `current_artist` read every changed song's track artists for 80 s. Tracks with several artists, no artist, or an MBID-less song are still re-synced. Covered by the merge's single-change tests and `test_track_with_an_extra_artist_is_resynced_to_its_one_mbid_artist`.
- History entries get time-ordered (UUIDv7) ids, both from the ORM and from the songs merge's `insert_history` step, so new rows append to the primary-key index instead of writing a random page each. Run 68 spent 230 s inserting 190k entries. A rolled-back benchmark of 190k entries on staging read 2.5k pages instead of 14k with a warm cache and 139k cold. Its uuid4 insert took 749 s cold and 21 s warm; with UUIDv7 and the index swap below, it took 4–8 s.
- Migration `0095` replaces the unused `(user_id, content_type_id, object_pk)` history index (1 GB on staging, never scanned) with `(content_type_id, object_pk, created_on)`, built `CONCURRENTLY`. An item's `history/` endpoint now reads it instead of scanning the whole table (3.2 s cold on staging's 17M entries).
- The songs merge reads each changed song's stored genre, playability and view count once, in `changed_song`, instead of joining `the_music_tree_genre_kit_track` and `grow_song` again in `capture_track_change` and `views_delta`. On staging run 68 (190k updated songs) those two steps took 29 s and 17 s, and 75 s and 22 s on the 2.2M-song run; the updates and playlist changes are identical. Covered by the existing merge tests (genre, playability and view-count changes).
- README lists the sources of the data served by `/v1/*` and their licenses; data derived from MusicBrainz tags stays under CC BY-NC-SA 3.0.

### Removed

- Criteria detail responses no longer include `tracks` or `descendants`. Use `library/songs/?genre=<uuid>` for songs and `genre-playlists/tree/` for the tree.

- The admin-only `GET library/songs/search/?q=&genreless=&cursor=` (title or artist substring, uuid-cursor pages of 50, every genreless song with an empty `q`) is replaced by the public search above: `genreless=true` becomes `genre=without`, and `q` is now required (2+ characters). The frontend's admin genre-assignment dialog must switch before this ships.

### Fixed

- Bump `the-music-tree-genre-kit` to v0.53.1: when a genre moves between the canonical and regional trees (heavy metal, Q38848, moving from regional to canonical), the tree import moves the existing genre instead of creating a namesake suffixed `"<name> (<id>)"` and flagged `has_name_conflict` until the other tree's next import. The genre keeps its uuid and song links.
- Restored the canonical Apache 2.0 license text: a sentence in the "Work" definition had been altered, so GitHub did not recognize the license.

## [15.1.0] - 2026-11-04

### Added

- Songs import parts accept an optional `genre_wikidata_id` (a Wikidata QID or `LOCAL:` key, else the part is rejected with 400). When it is sent, the merge resolves the song's genre by that id, preferring the canonical tree when both trees hold it. This removes the ambiguity of the labels present in both trees, which grow imports as `"X (Qid)"`. Without it, the genre still resolves by `genre_name`. A sent id that matches no genre leaves the song without a genre and counts as skipped. Migration `0092` adds the staging column. Covered by `test_import_resolves_genre_by_wikidata_id_canonical_first` and `test_import_with_unknown_wikidata_id_ignores_the_name_and_counts_skipped`.
- `GET genres/<uuid>/` returns `wikidataId` (null for a tag), so a client can link a genre to Wikidata without a second lookup. Covered by the two `wikidata_id` tests in `test_detailed.py`.
- The region-map import accepts an optional `overviewItemId` per region (a region's "Music of X" genre) and optional `worldChildIds` / `worldZoneIds`; it rejects an `overviewItemId` that is not one of the region's listed genres, and any `childIds` / `zoneIds` / world id that names no region. Indexes without these keys still merge. Covered by three tests in `tests/integration/region_map/test_region_map.py`.

### Changed

- `genealogy/import/` requires an integer `sitelinks` (>= 0) on every tradition (the pipeline's Wikidata sitelinks count, which the genealogy chart uses to rank labels); a snapshot without it is rejected with 400. The stored document keeps the field, so `GET genealogy/` serves it. Covered by `test_invalid_shape_then_400_and_nothing_stored`.

### Improved

- The songs import merge no longer runs the `views_count_song_update` statement trigger on its bulk `grow_song` update (its transition tables have no indexes or statistics: 250 s vs 45 s for 100k rows on staging). The merge computes the same per-playlist `views_count` delta set-wise from `changed_song` and applies it after the update; interactive song edits keep the trigger. Migration `0091` adds the transaction-local `grow.skip_views_count_song_update` guard; the existing Postgres views_count tests cover the invariant.

### Fixed

- `docs/api/genres.md` listed only some history `action` values, leaving out `side_changed` (recorded by the admin side toggle), `genre_changed` and `updated`; clients built from it rejected a genre's history once its side changed. The docs now list the full `HistoryAction` enum, and `test_history_action_docs.py` fails when they drift.
- Migration `0090` failed with `relation "grow_region_map_snapshot_file" does not exist` when it was the only pending migration and snapshots existed (staging deploys stuck on 14.8.0): it now deletes the snapshots before dropping the table. Covered by `test_region_map_tileset_index.py`.

## [15.0.0] - 2026-11-03

### Changed

- **Breaking:** the region map no longer stores or serves GeoJSON. The geometry moves to one immutable vector tileset (`regions/<sha256>.pmtiles`) on object storage, referenced by the new `tileset` sha256 of `GET /v1/regions/map/`'s index, so stats and geometry switch atomically. A region map import run now uploads `index.json` only; the merge refuses an index without a valid `tileset`, one still carrying `files`, or any other uploaded path, and keeps a single snapshot. Tested on SQLite and, for the merge, on Postgres.
- Documented the scene-split invariant and where it is enforced in `AGENTS.md`.
- Stop tracking `.pr-descriptions/` (throwaway PR body drafts) and gitignore it, so they no longer show up as untracked files or get committed.

### Removed

- `GET /v1/regions/map/files/{sha256}/` and the `RegionMapSnapshotFile` table. Migration `0090` drops the table and deletes every stored snapshot and GeoJSON blob (not restored on reverse), so `GET /v1/regions/map/` answers 404 until the pipeline imports its first tileset-based region map.

### Added

- `region_overrides` geohistory curation list (`entity_id`, `region_id`, `reason`): forces the region of a genealogy column's entity, for transcontinental states and religions. `region_id` is restricted to `americas`, `europe`, `africa`, `asia`, `oceania`, `religions`. Required by the pipelines curation ingest, which fails when the list is missing from `curation/export/`. Covered by `test_curation_api.py`.

### Fixed

- `side="pop"` is rejected (400 on edit, import rejected) on children of the Mainstream Pop root, which has no pop/core split. Covered by `test_edit_curation_rules.py` and `test_side_import.py`.

## [14.8.0] - 2026-11-02

### Added

- Scene-split guard: a genre whose children include a commercial/underground scene node must have exactly one commercial and one underground child. Curation writes and admin reparents that would add a third child, or a second node of the same scene, are rejected (400 for admin edits). Covered by `test_scene_split.py`.

### Changed

- Bump `the-music-tree-genre-kit` to v0.53.0, whose tree import rejects a scene split that isn't one commercial plus one underground child.

### Fixed

- Core electronic held 26 children on prod instead of its commercial and underground scene nodes. Migration `0088` moves the 24 stray genres under Electronic dance music or Underground electronic (including the manually edited ones the tree import would have kept), and the seed CSV matches. Covered by `test_core_electronic_strays_migration.py`.

## [14.7.1] - 2026-11-01

### Changed

- Use explicit deployment SSH and application origin variables in deployment workflows.

- Share agent guidance and migration review rules across Claude and Codex, with a drift check.

## [14.7.0] - 2026-10-30

### Added

- Admins can flip a genre between the pop and core side of its root: `PUT /v1/genres/<uuid>/` accepts `side` (`core` | `pop`). The model still rejects a pop side off a root's direct child or a second pop child under the same root (400). An admin flip locks the genre, records a `side_changed` history entry and, on the canonical tree, writes (→ pop) or deletes (→ core) the matching `canonical_genre_pop_side` curation row. Covered in `tests/integration/criteria/test_edit_curation_rules.py`.

### Changed

- `canonical_genre_pop_side` is keyed by `(root_item_id, pop_child_item_id)` instead of genre names, so a rename no longer orphans a pop-side rule. Migration `0087` re-keys existing rows and fails if a row names a genre outside the seeded set. Requires the matching pipeline release, which reads the new columns.

## [14.6.0] - 2026-10-30

### Fixed

- The genre reparent latency SLO test always moves the same genre and never picks a pop-side one, which the API rightly rejects under a root that already has a pop child. It used to pick a random genre and failed intermittently with 400.

### Added

- Region map snapshots: the pipeline uploads the region map index and GeoJSON files through `regions/map/import-runs/` (the chunked songs/artists protocol), grow stores each file once by content hash and swaps the active snapshot atomically, keeping the previous one. `GET /v1/regions/map/` serves the index with an `ETag` and `304`, `GET /v1/regions/map/files/{sha256}/` serves each file gzip-compressed (honouring `Accept-Encoding` q-values, `gzip;q=0` gets the inflated body) and cached as immutable, each encoding with its own `ETag`. A `delta` import run is refused with 400 at creation (region maps are full snapshots only), and a part line holding `NaN`/`Infinity` or nested too deeply is refused with 400. Migration `0086` adds the tables and the `region_map` import kind. Tested on SQLite and, for the merge, on Postgres.

## [14.5.0] - 2026-10-29

### Added

- Genre playlists expose `viewsCount`, the sum of the YouTube view counts of the playable songs behind `tracksCount`, on the list, detail and `genre-playlists/tree/` payloads so clients can size the genre tree by views. Migration `0085` adds `CriteriaPlaylist.views_count`, backfills it, and keeps it current with database triggers (statement-level on Postgres) on playlist rels and `grow_song.youtube_view_count`, so the songs merge, curation edits and cascade deletes all stay in sync and the cached tree refreshes on its own. Tested on SQLite and, for the merge, on Postgres.

### Security

- Bumped `the-music-tree-genre-kit` to v0.52.1: genre tree import and `Genre.summary_source_url` now accept only `http(s)` URLs (migration `0084` records the validator). Covered by `tests/integration/criteria/test_summary_source_url_import.py`.

## [14.4.1] - 2026-10-29

### Changed

- The ambiguous MusicBrainz tags `r&b` (Rhythm and blues by default, with blues/jazz hints) and `trap` (trap music by default, EDM trap music alongside electronic dance music) are now seeded in the `genre_disambiguation` and `genre_disambiguation_context` curation lists (migration `0083`; seed CSVs updated to match, covered by the existing seed round-trip tests).

## [14.4.0] - 2026-10-29

### Security

- Artist bulk import now rejects link URLs that are not `http(s)`, so a `javascript:` or `data:` link can no longer reach the artist panel (image URLs were already checked). Covered by `tests/unit/bulk_import/test_artist_part_loader.py`.

### Changed

- Core electronic's 49 direct children are now split under its two scene nodes: 9 under Electronic dance music (commercial), 40 under Underground electronic (migration `0082` rewrites their `main_parent` curation entries; `manual_main_parent.csv` seed updated to match, covered by the existing seed round-trip tests).

### Added

- `GET /v1/artists/<uuid>/genre-counts/` (public) returns `[{genrePlaylist, songsCount, tracksCount}]` for the genre playlists whose subtree holds one of the artist's songs (ancestors included, Genreless for genre-less songs), so the genre tree can be pruned to an artist's footprint. `songsCount` counts all songs, `tracksCount` the playable ones. At most 3 queries. Tests in `tests/integration/artist/test_artist_genre_counts.py`, `tests/integration/perf/test_query_budgets.py` and `perf/test_latency_slo.py`.
- Song and artist import merges return `stepTimings` (`[{label, rowcount, ms}]` per SQL step) in their task result, so the import status endpoint shows where a merge spends its time. Tests in `tests/integration/track/song/test_song_import_runs.py` and `tests/integration/artist/test_artist_import_runs.py`.
- Artist detail exposes a nullable `image` (`{url, pageUrl, author, license, licenseUrl}`): a 500 px Wikimedia Commons photo, imported from the Gold artists' `image` key (parts without it import as no image). Showing it requires its attribution (author and license, linked to `pageUrl`); `author` and `licenseUrl` can be null; `url` and `pageUrl` must be https, `licenseUrl` http(s). Migration `0081` adds the columns with an `artist_image_complete` constraint. Tests in `tests/unit/bulk_import/test_artist_part_loader.py`, `tests/integration/artist/test_artist_import_runs.py`, `tests/unit/serializer/model/artist/test_detailed.py` and `tests/unit/model/artist/test_artist.py`.

### Improved

- Song import merge carries only new, adopted and changed songs (title, genre, YouTube fields, year, artist credit) through its write steps, and the artists import updates and inserts artists and albums with set-based statements instead of `ON CONFLICT`: an unchanged run no longer pays for the whole staged volume. Tests in `tests/integration/track/song/test_song_import_runs.py`.

### Fixed

- A song or artist import-run part or deletions upload cut short (client disconnect, or fewer bytes than `Content-Length`, or a malformed one) now answers 400 instead of 500 or a later invalid-gzip error; covered by unit and action-level tests.

- Import-run part and deletions uploads are read fully into a spooled temp file before the `COPY` starts, so a slow or truncated upload no longer runs inside the statement and trips the web `statement_timeout` (seen as 502s on 19 MB song parts). A truncated body still returns 400 `body is not valid gzip`. Tests in `tests/unit/view/test_bulk_import_spooled_body.py`.

## [14.3.0] - 2026-10-28

### Added

- Genres expose a nullable `scene` (`commercial` | `underground`), curated through the new `canonical_genre_scene` gold list and imported with the tree (genre-kit 0.52.0). Electronic dance music (`commercial`) and the new `Underground electronic` node (`underground`) now sit side by side under Core electronic. `scene` is on genre and genre-playlist outputs and filterable on `genres/`. Migration `0080` seeds the curation rows; `scene` and the new node reach genres at the next pipeline tree import. Tests in `tests/integration/curation/test_scene.py`.

## [14.2.0] - 2026-10-27

### Added

- Gold curation lists `genre_disambiguation` (candidate genres of an ambiguous MusicBrainz tag such as `r&b`, at most one flagged `is_default`) and `genre_disambiguation_context` (a context genre that, on a song, points the tag to one candidate): editable through the curation endpoints and included in the curation export as `manual_<list>.csv`, with `context_item_id` as an item id column. Tested in the curation API suite.

## [14.1.1] - 2026-10-27

### Fixed

- **Prod deploy rolling back on slow migrations**: migrations now run as a CI release phase instead of at container start
  - `build-and-deploy.yml` runs `manage.py migrate` once per deploy, from the exact image digest, with the app's current Coolify env, before Coolify is triggered; `start-server.sh` only runs `migrate --check`
  - Migration `0075` is idempotent on PostgreSQL, so the half-applied run left on prod by the killed deploys resumes instead of failing on `column "folded_name" already exists`

## [14.1.0] - 2026-10-27

### Added

- Songs carry the video's YouTube view count: the song import accepts an optional non-negative `youtube_view_count` (null when unknown), stored on `Song` and exposed as `youtubeVideo.viewCount`; a curator changing a song's video resets it. Tested for import (full and delta), validation, listing and curation.
- Genealogy snapshot: `POST genealogy/import/` (pipeline key or admin) validates the pipeline's `4_genealogy.json` (`columns`, `bands`, `successions`, `traditionLinks` lists; `traditions` items with `wikidataId`, `label`, `start`, `end`, `anchorId`, `inCanonicalTree`) and stores it whole as a `GenealogySnapshot` with its sha256 checksum, recorded as an `ImportRun` of kind `genealogy` for pipeline imports (admin imports are not recorded); an unchanged checksum creates no snapshot (200 instead of 201). Public `GET genealogy/` returns the latest document with `ETag` = checksum and `304` on `If-None-Match`. Tested in the genealogy suite.
- `curator` role: a second static key, `CURATION_API_KEY`, lets an agent read and write `curation/<list>/entries/` (history attributes its writes to the `curation-bot` user) without the admin Google token. The pipeline key keeps its export-only scope. **BREAKING:** `CURATION_API_KEY` is a required env var; set it before deploying.
- Geohistory curation list `entity_additions` (QIDs only): Wikidata items the `geohistory` pipeline ingests as cultural entities although no bulk class covers them, such as an archaeological site or a historiographical region. Tested in the curation API suite.
- Geohistory curation lists `tradition_additions`, `tradition_exclusions`, `tradition_placement_overrides` and `tradition_link_overrides` (Wikidata QIDs, `kind` `lineage|association`, `action` `add|remove`, a blank placement field keeps the derived value): editable through the curation endpoints and included in the curation export as `manual_<list>.csv`, with a `tradition_id` column kind and tests.

### Changed

- `Artist.recording_count` (`recordingCount`) counts every song crediting the artist, playable or not, instead of playable ones only: an artist whose songs have no video yet (Bob Marley) no longer shows 0 nor ranks below artists with a single matched song in artist search. A migration backfills existing artists; the songs import keeps it current. Tested against Postgres.

### Improved

- Artist search (`/v1/artists/search/`) answers in tens of milliseconds instead of 3-8 seconds: artists and aliases keep a stored folded name (`folded_name`) behind trigram indexes, the name and alias matches are two index-driven queries merged and deduplicated instead of one full-table scan with per-row subqueries, and results are cached in Redis for an hour (dropped when an artist import merges). **Deploy note:** migration `0075` adds stored columns, which rewrites `grow_artist` and `grow_artist_alias` under an exclusive lock (about a minute on production), so apply it outside an artist import run. Tested against Postgres (deduplication across name and aliases, cache hit, invalidation by import).

### Fixed

- Reparenting a genre onto one of its additional primary parents drops that edge instead of returning a 400, and the `secondary_parents` `add` rule of a secondary edge that became the main parent is dropped even without an actor (it would make the pipelines' gold export raise).

## [14.0.0] - 2026-10-26

### Removed

- **Breaking:** the `/v1/library/recordings/` and `/v1/library/youtube/` route aliases; use `/v1/library/songs/`.
- **Breaking:** the genre `essentialTracks` output and input key; use `essentialSongs`.

## [13.2.1] - 2026-10-26

### Fixed

- Reparenting a genre onto one of its secondary parents drops that edge and its `secondary_parents` `add` rule (it was rejected with a 400 before); a `remove` rule is kept, so it applies again if the main parent later moves away.

## [13.2.0] - 2026-10-26

### Changed

- Renamed grow's catalog entry `Recording` to `Song` and a genre's `essential_tracks` to `essential_songs`, matching the glossary (a Recording is only the MusicBrainz entity). Migration `0072` renames the model and table (`grow_recording` to `grow_song`), the genre field and its through table, and the `recording_genre` / `essential_tracks` curation lists to `song_genre` / `essential_songs` (reversible). `musicbrainz_recording_id` is unchanged. Tests moved to `tests/integration/track/song/`.
- `/v1/library/songs/` is the canonical route; `/v1/library/recordings/` stays as a legacy alias for one release.

### Deprecated

- `/v1/library/recordings/`: use `/v1/library/songs/`. To be removed in the next release.
- Genre output `essentialTracks` (a duplicate of `essentialSongs`) and input `essentialTracks` (`essentialSongs` wins when both are sent). To be removed in the next release.

## [13.1.1] - 2026-10-26

### Fixed

- `GET /artists/search/` no longer authenticates the request, so a bearer token from another BTMT app (e.g. hear) is ignored instead of rejected.

## [13.1.0] - 2026-10-26

### Added

- Geohistory curation lists `entity_exclusions`, `entity_membership_overrides` and `entity_time_span_overrides` (entity ids are Glottocodes or Wikidata QIDs, years are optional integers): editable through the curation endpoints and included in the curation export the geohistory pipeline reads, with `entity_id` and `int` column kinds and tests.
- Artist search data: `Artist.disambiguation` and `Artist.recording_count` (playable recordings, refreshed by the song import), an `ArtistAlias` model, and trigram GIN indexes on the accent-folded artist and alias names (`pg_trgm` + `unaccent`, built concurrently). The artist bulk import accepts optional `disambiguation` and `aliases` and resyncs them per artist. Postgres tests cover the alias round-trip, stale deletion, validation and `recording_count`.
- `GET /artists/search/?q=&limit=`: public, throttled artist typeahead over names and aliases (accent-insensitive, typo-tolerant, ranked by exact, prefix, similarity, then `recordingCount`); special-purpose artists are excluded. Tested against Postgres.

### Changed

- Genre searches by `name` (e.g. `GET /genres/?name=techno`) list the best matches first — exact, then prefix, then contains — so a short exact match such as "Techno" is no longer pushed past the first page by "Acid techno"; genre-kit 0.51.0.

### Fixed

- Moving a genre with hundreds of tracks under a large parent (e.g. Contemporary R&B under Pop hip-hop) no longer hits the 30s worker timeout and returns a 500: genre-kit 0.50.1 moves tracks with set-based SQL. A query-budget test (constant query count) and a Postgres latency SLO guard the reparent.

### Added

- Wikidata item catalog: `POST curation/wikidata-items/` (pipeline) replaces a `WikidataItem(item_id, label)` table holding every item the pipeline knows, pruned and `LOCAL:` ones included; `GET curation/items/?q=` (admin) searches items by name or id across the canonical tree, the catalog and pending additions. Tests cover push, replace, validation, auth and search.
- Curation lists expose `columnSpecs` (`{name, kind: item_id|bool|text, optional}`) and the history response a `labels` map, so clients no longer hardcode column kinds or show bare QIDs.

### Changed

- Curation item names are resolved by one function: canonical tree name, else catalog label, else the name given to a pending addition; entries, rules and history all use it.
- **Breaking:** curation lists no longer carry the derived names `item_label`, `parent_label` and `recording_label` (rows, CSV headers, seeds); they are resolved from the catalog or the tree. In `canonical_parent_additions` and `regional_overview_additions`, which create a node, `item_label` becomes `label`. A data migration rewrites existing entries, and the admin edit paths stop filling the names. Tests updated.

## [13.0.2] - 2026-10-22

### Improved

- The large track, track-artist and recording tables get absolute autovacuum/autoanalyze thresholds (200k/100k changed rows) instead of the default 20%/10% scale factors, which a nightly delta merge never reached on ~30M-row tables, so they were never vacuumed or analyzed.
- The songs import merge no longer scans every owner track to match staged songs, and re-syncs track artists in one scan instead of two, cutting about 1 min 30 s off a 500k-song delta.

### Fixed

- The Docker image now includes `wget`, so Coolify's healthcheck fallback no longer logs "wget: not found".

## [13.0.1] - 2026-10-22

### Fixed

- Migration 0065 no longer aborts the deploy when a `genre_precedence` name has no canonical genre: names also resolve through the " music" suffix, and pairs naming an unresolvable genre are dropped with a warning.

## [13.0.0] - 2026-10-22

### Breaking

- Curation list `umbrella_canonical_genres` renamed `non_stylistic_genres` (appellations without a coherent style, still dropped from the canonical tree); entries and review items are migrated, and `curation/export/` serves the new name.
- Curation list `genre_precedence` is now keyed by Wikidata ids (`item_id`, `over_item_id`, `reason`) instead of MusicBrainz tag names. Migration 0065 converts existing entries via canonical genre names then `genre_alias`, drops pairs already in a lineage, and fails listing any name it can't resolve.

### Added

- Umbrella genres: `Genre.is_umbrella` (canonical genres kept only to group sub-genres), set from the tree import's `isUmbrella` (`the-music-tree-genre-kit` v0.49.0) and exposed as `is_umbrella` on genres, genre playlists and the tree endpoint, with `?is_umbrella=` on genres.
- Curation list `umbrella_genres`; an entry for a genre with no sub-genre is rejected.
- Assigning a recording to an umbrella genre is rejected with a 400.
- `GET recordings/?genre_is_umbrella=true` lists the recordings still to refine.

### Fixed

- SQLite test databases lost the `grow_genre` tree-version triggers when `is_umbrella` was added; migration 0064 recreates them.

## [12.16.0] - 2026-10-20

### Fixed

- Local `docker compose up` crashed at startup with `KeyError: 'WEB_DB_STATEMENT_TIMEOUT_MS'`: the dev override now sets it (30000, same as production).
- `the-music-tree-genre-kit` bumped to v0.48.1: bulk inserts chunk by the connection's parameter limit (999 on SQLite, 65535 on Postgres), and a genre summary source URL without a summary is rejected. `test_largest_then_ok` is back to 3000 rows. A test pins that clearing a genre summary upserts a `summary_overrides` row with an empty summary, nulls `summary_source_url` and locks the genre.

## [12.15.0] - 2026-10-20

### Fixed

- A songs or artists import merge lost to a worker restart (a redeploy killed the django-q2 worker mid-merge; the Redis broker never redelivers) is enqueued again by the next import status poll, instead of staying `pending` forever. `BulkImportRun` records `started_on`, `user_id` and `record`; the merge holds a per-run Postgres advisory lock, so a free lock on a started run means its worker died. `task_id` is now the run's task group (`import-run-<runId>`). Postgres tests cover requeueing a lost merge and leaving a merely queued one alone.

### Added

- `GET genres/<uuid>/overview/` returns `description` (Wikidata short description) and `summarySourceUrl` (the Wikipedia page the summary came from; `null` for non-genre criteria). An admin summary edit clears `summary_source_url`, so a hand-written summary carries no Wikipedia attribution. Bumps `the-music-tree-genre-kit` to v0.48.0 (migration `0063` adds the two genre columns). Tests cover the overview fields and the attribution being cleared.
- `POST curation/wikidata-resolutions/` review items accept an optional validated `evidence` (the item's current Wikidata label, last edit, P31/P279 values, whether it has a P2341, the colliding curation list), and `GET curation/review/` returns it, so the admin can see why a rule was dropped. Integration tests cover the round trip and rejected keys.

## [12.14.1] - 2026-10-19

### Fixed

- Canonical tree import no longer fails with "Post-apply state does not match the imported payload" when a QID also exists in the regional tree (`the-music-tree-genre-kit` repinned to v0.47.1).

## [12.14.0] - 2026-10-19

### Added

- Each assign-genre `previous` item carries `undoable` (false when the previous genre has no wikidata id, so no curation list can restore it).
- Delta mode for the songs and artists import runs: `POST …/import-runs/` accepts `{"mode": "delta"}`, and `PUT …/import-runs/<runId>/deletions/` takes the gzip NDJSON ids to delete. A delta merge upserts only the uploaded rows and deletes only the listed ones (locked tracks and credited artists stay), instead of deleting everything missing from the run, so the nightly sync no longer re-sends the whole catalog. Full mode is unchanged. Postgres integration tests cover both kinds.

### Fixed

- Editing a recording's YouTube video now records the actor and an `UPDATED` history entry.
- Aliasing a genre to one of its own descendants is rejected with 400 (also in the preview); moved essential tracks are now written as curation rules.
- `PUT` on a genre only writes summary/essential-tracks rules and locks the genre when those values actually changed. Tests cover each.

## [12.13.0] - 2026-10-19

### Added

- Admin curation endpoints (IsAdmin): `POST library/recordings/assign-genre/` (returns `previous` for Undo), `PATCH library/recordings/{uuid}/` for `youtubeVideoId` / `youtubeUnplayableReason` (YouTube Data API lookup), `GET library/recordings/search/`, `GET genres/{uuid}/link-suggestions/`, `POST`/`DELETE genres/{uuid}/secondary-parents/{parentUuid}/`, `POST genres/{uuid}/alias-of/` with `GET .../alias-of/preview/`, and `summary` / `essentialTracks` on `PUT genres/{uuid}/`. Each edit is recorded as a curation rule so pipeline syncs keep it; integration tests cover each endpoint.
- Curation lists `recording_genre`, `recording_youtube_video`, `essential_tracks`, `summary_overrides` and `secondary_parents`.
- Required `YOUTUBE_API_KEY` setting (fails fast when missing).

### Changed

- `regional_secondary_parents` is merged into `secondary_parents` (migration 0058 moves existing rows).

## [12.12.0] - 2026-10-19

### Added
- **Curation Wikidata resolutions**: `POST curation/wikidata-resolutions/` (`X-API-Key` or admin) remaps curation entries whose item id Wikidata redirected, with history (null actor), and stores the ids the pipeline couldn't resolve (redirect conflict, deleted, not in tree) as review items, replaced on each report (model `CurationReviewItem`, migration `0057`). `GET curation/review/` (admin) lists them. Tests: `tests/integration/curation/test_wikidata_resolutions.py`.

## [12.11.0] - 2026-10-19

### Added

- **Pipeline runs**: kind `sync` (admin-only, never superseded) replays the last complete Gold output into grow, and stages `uploading_artists` and `merging_artists` report the artists import (migration `0056`). Tests: `tests/integration/import_run/test_pipeline_run.py`.
- **Curation export**: `GET curation/export/` returns `exported_on` (ISO 8601), the export's instant, recorded as the last export when the pipeline key fetches it.

### Changed

- **Genre tree import**: an `X-API-Key` import requires `curationExportedOn`, the curation export its Gold was built from, and sets `applied_export_on` to it, so replaying an older Gold leaves later edits pending. 400 if missing, unparseable or later than the last export. Admin imports are unchanged. Tests: `tests/integration/curation/test_curation_status.py`.

## [12.10.3] - 2026-10-16

### Fixed

- **Artists import**: the merge now scales linearly with run size. The old one timed out on 1.87M artists (django-q 14400 s) from `NOT IN` over unindexed temp tables and per-step re-expansion of the JSON arrays. Each array is expanded once into typed, keyed, ANALYZEd temp tables; children are diffed against the desired set (an unchanged re-run deletes and inserts nothing); stale artists are found with `NOT EXISTS`. Test: `tests/integration/artist/test_artist_import_merge_scaling.py` (4x the rows must take under 14x the time, best of two; the old merge took 26x).
- **Bulk imports**: django-q kills a timed-out merge without running its cleanup, leaking its staging rows and committed run. Creating a run now also sweeps committed runs older than twice the task timeout (a queued run may wait one full merge before it starts). Test: `tests/integration/artist/test_artist_import_runs.py`.

### Changed

- **Bulk imports**: a `LOGGING` config sends the `grow.bulk_import` logger at INFO to the console; every merge step logs its rowcount and duration (`bulk import step <label> rowcount=<n> in <ms> ms`), for songs and artists.
- **Artists import**: link URLs are capped at 2048 bytes (400 above), so the new `ArtistLink (artist, kind, url)` unique constraint (migration `0055`) stays within a btree key. Identical duplicate memberships collapse to one row only for rows written by the new merge; existing duplicates in the database are not removed.

## [12.10.2] - 2026-10-15

### Fixed

- **Bulk imports**: a large part PUT (a 250k-row, 200 MB artists part) got the gunicorn worker OOM-killed under the 256 MB limit. On Linux psycopg does not flush COPY data, so libpq buffered every row Postgres had not consumed yet, up to the whole part. `copy_part` now waits for each 128 KB chunk to reach the server, so peak memory no longer grows with part size (355 MB part: 388 MB peak RSS before, 110 MB after). Covers songs and artists parts. Test: `tests/integration/artist/test_artist_import_runs.py`.

## [12.10.1] - 2026-10-15

### Fixed

- **Artists import**: release-group titles longer than 256 characters (real MusicBrainz titles reach 890) failed the whole part with 400. `ALBUM_NAME_LEN_MAX` is now 2048, matching artist names and track titles, so titles are stored verbatim. Migration `0054` widens `Album.name` (metadata-only in Postgres). Tests: `tests/integration/artist/test_artist_import_runs.py`.

## [12.10.0] - 2026-10-15

### Added

- **Reliability**: gunicorn web workers set a Postgres `statement_timeout` from the required `WEB_DB_STATEMENT_TIMEOUT_MS` env var (read in `grow/wsgi.py`, so `migrate` and the import cluster are unaffected). A cancelled query returns 503 `query_timeout` instead of hanging until gunicorn's SIGKILL. Test: `tests/unit/view/test_exception_handler.py`.

### Changed

- **Recordings**: `library/recordings/?withTotal=false` without `page` now paginates by keyset cursor over `(genre, uuid)` (requires `genre`; `ordering` and `from` are rejected with 400), so each page is one index range scan at any depth instead of an OFFSET walk over ~31M rows. `next` carries an opaque `cursor`; `page`, `totalPages` and `overallTotal` are `null`. With `page` the OFFSET path is unchanged. Bumps genre-kit to v0.47.0 (`(genre, uuid)` index, migration `0012` builds it concurrently) and api-kit to v0.10.4. Tests: `tests/integration/track/recording/test_list.py`.

## [12.9.2] - 2026-10-15

### Fixed

- **Recordings**: `library/recordings/?withTotal=false` returned 400 `invalid_filter` in prod, because `CamelToSnakeMiddleware` rewrites the param to `with_total` before the filterset and pagination see it. `NO_TOTAL_PARAM` is now `with_total`. `tests/settings.py` now shares prod's `MIDDLEWARE` (`grow/middleware_settings.py`), so tests exercise the same query-param rewriting. Test: `tests/integration/track/recording/test_list.py`.

## [12.9.1] - 2026-10-15

### Changed

- **Songs import**: each NDJSON line must carry `first_release_year` (integer 0..32767, or `null` when unknown); a line without the key is rejected (400, nothing staged) instead of silently nulling the stored year. Pipelines Gold v6.2.0+ always writes it. Test: `tests/integration/track/recording/test_song_import_runs.py`.

### Fixed

- **Recordings**: `albumYear` ordering only falls back to four-digit album years, so an album year like `"70"` no longer sorts as year 70. Test: `tests/integration/track/recording/test_filters.py`.
- **Recordings**: `?from=<recording uuid>` looks the anchor up in one query, so an anchor removed mid-request gives a 404 instead of a 500.

## [12.9.0] - 2026-10-15

### Added

- **Recordings**: `library/recordings/?withTotal=false` skips the `COUNT(*)` and the `created_on` sort: pages are ordered by pk and `next` comes from fetching one extra row. `overallTotal` and `totalPages` are `null`. Without the param nothing changes. Lets the genre detail panel page huge subtrees without timing out. Test: `tests/integration/track/recording/test_list.py`.

### Fixed

- **Recordings**: `library/recordings/?genre=<uuid>` 500'd on large genres (gunicorn worker timeout): the genre-or-descendants `OR` with a subquery forced a seq scan over all recordings. Descendant ids are now materialized into a single `IN` list so the genre index is used. Test: `tests/integration/track/recording/test_list.py`.

## [12.8.0] - 2026-10-14

### Added

- **Recordings**: `library/recordings/?playable=true|false` (video set and not marked unplayable) and `?from=<recording uuid>` (start the list at that recording in the current ordering; 404 if not in the list, 400 if not a UUID).
- **Artists**: read-only `isSpecialPurpose` on the minimal artist payload, true for the 9 special-purpose MBIDs.

### Changed

- **Recordings**: `albumYear` ordering uses the new `first_release_year` (migration `0053`), falling back to a four-digit album year, so recordings without an album are ordered too. Covered by filter and serializer tests.

## [12.7.0] - 2026-10-14

### Added

- **Play from a track**: playlist `tracks/` endpoints (`genre-playlists/<uuid>/tracks/` and the other playlist routes) accept `?from=<track uuid>` and start the list at that track, in play order, so clients get it in one request instead of paging. A track not in the playlist gives a 404 and a non-UUID `from` gives a 400 (genre-kit v0.46.1, api-kit v0.10.2, which also turns any DRF `NotFound` into a 404 instead of a 500). Covered by a genre playlist tracks test.

## [12.6.0] - 2026-10-14

### Fixed

- **Artists**: `tracksCount` counts only recordings with a genre, matching `library/recordings/?artist=`; the detail keeps `createdOn` and `updatedOn`; imported release-group years must be four digits so album years sort chronologically. Covered by serializer and part-loader tests.
- **Songs merge**: a song without an artist MBID is no longer credited to a namesake artist that has one. Covered by a Postgres merge test.

### Documentation

- `docs/api/artists.md`: album `year` is a string, and `albumYear` ordering only applies to recordings with an album.

## [12.5.0] - 2026-10-14

### Added

- **Dev seed**: `docker compose up` on an empty DB now seeds it with the pinned `perf/fixtures/` Gold snapshot (genre trees and songs, through the nightly sync's import endpoints), so a fresh dev setup has a working genre tree without the multi-GB prod restore.
- **Recordings**: `library/recordings/` serves the track library (CRUD, `songs/import-runs/`, `songs/import/<taskId>/status/`). Track payloads gain a nested `youtubeVideo: {id, unplayableReason} | null`. Covered by list, playlist-page and legacy-route tests, plus a Postgres merge test for essential tracks.
- **Genre filter**: `library/recordings/?genre=<uuid>` lists a genre's recordings and those of its primary descendants, with or without a video. Covered by a filter test.
- **Artist page data**: artists gain MusicBrainz details (`musicbrainzArtistId`, `type`, `country`, `beginYear`, `endYear`, `ended`), group memberships (years, `ended`, roles), links and release-group albums (`primaryType`, `secondaryTypes`); `artists/{uuid}/` returns them with `memberOf` and `tracksCount` (see `docs/api/artists.md`). Migration `0052`. Covered by serializer, model and query-budget tests.
- **Artists import**: `artists/import-runs/` (create, gzip NDJSON parts, commit) and `artists/import/<taskId>/status/`, run by the nightly pipeline after songs: a Postgres merge upserts artists on MBID, replaces their memberships, links and release-group album credits, and deletes uncredited artists missing from the run. Covered by part-loader, protocol and Postgres merge tests.
- **Recordings filters**: `library/recordings/?artist=<uuid>` and `?ordering=title|-title|albumYear|-albumYear` (nulls last). Covered by filter tests.

### Changed

- **Bulk import runs**: `SongImportRun` becomes `BulkImportRun` (table `grow_bulk_import_run`) with a `kind`, so creating a run only abandons uncommitted runs of its kind.
- **Songs merge**: song artists are upserted on their MusicBrainz ID (adopting a legacy name-matched artist), and the merge no longer deletes orphan artists, the artists import owning their lifecycle. Covered by a Postgres merge test.
- **Artist payloads**: the artist list uses the simple serializer (`tracksCount`, no embedded tracks) and the detail no longer embeds tracks; fetch them with `library/recordings/?artist=<uuid>`.
- **Playable-only playlists**: genre playlists hold only playable recordings (YouTube video and no unplayable reason), via genre-kit v0.45.0's `_is_playable` hook and the bulk-import merge, which now adds or drops rels when playability changes and closes the position gaps. Migration `0051` drops existing unplayable rels and renumbers. Covered by manager, Postgres merge, migration and playlist-page tests.
- **Recording rename**: the `YoutubeTrack` model is now `Recording` (table `grow_recording`, migration `0050`; the essential-tracks join column becomes `recording_id`). The library list now includes recordings without a YouTube video; genreless ones stay hidden.
- A root genre may have at most one `side="pop"` direct child. Genre-kit v0.44.0 rejects a second one on save and on tree import (400, `REFERENCE_INVALID`), and the curation `canonical_genre_pop_side` list rejects a second pop child for the same root (400).

### Deprecated

- `library/youtube/` (alias of `library/recordings/` whose list still hides recordings without a video) and the flat `youtubeVideoId` / `youtubeUnplayableReason` track fields, superseded by `youtubeVideo`. Kept until consumers migrate.

## [12.4.0] - 2026-10-13

### Added

- Pipeline run requests now record their origin: `trigger` (`manual` or `scheduled`) and `requestedBy` (the requesting admin's email, or `null`). The pipeline API key can `POST pipeline/runs/` to queue the nightly `full` run as `scheduled` (`curation` returns 400); an admin's request is `manual`. Migration `0049` adds both fields, marking existing rows `manual` with no requester.
- `GET pipeline/runs/` lists past run requests, newest first, paginated (admin only).

## [12.3.0] - 2026-10-13

### Improved

- The cold (uncached) genre-tree response no longer spends ~3–4 s on Postgres JIT compilation: JIT is now off for the app's database connections.
- The cold genre tree is now built from plain `.values()` rows instead of hydrating ~1.7k model graphs through `CriteriaPlaylistSimpleSerializer`, with byte-identical JSON. Its track count uses genre-kit v0.43.2's index-only `Count("*")`. Local cold p50 went from ~3.1 s to ~1.2 s, so the perf SLO is tightened from 3000 ms to 2400 ms.

### Changed

- The shared filters and the criteria/playlist filtersets now come from api-kit v0.10.0 and genre-kit v0.43.0 instead of a local copy under `grow/filtering/`. Query params are unchanged.

### Added

- Genre playlist responses now include `criteria.wikidataId` (the root's QID or `LOCAL:` key) via genre-kit v0.41.0, so tree clients can key per-root colors on a stable id.

### Fixed

- The genre tree now follows genre moves made by the curation import. A playlist's `parent` and `root` are derived from its genre (genre-kit v0.42.0) instead of being stored in a second copy that the import's bulk writes skipped. Migration `0048` drops `grow_criteria_playlist.parent_id` and `root_id`. The response shape is unchanged.
- The manual-playlist and playlist `name` filters now match on the stored `_name` column (fixed in genre-kit v0.43.0).
- Invalid-UUID errors from the `parent` filter are reported under `parent` again instead of the internal ORM path (genre-kit v0.43.1, api-kit v0.10.1).

## [12.2.0] - 2026-10-12

### Added

- Pipeline runs on demand: `POST pipeline/runs/` with `{"kind": "curation"|"full"}` (admin) queues a request, either a rebuild of the canonical tree and songs from current curation or a full ingestion (the nightly run), returning 409 while any request is queued or running (one heavy run at a time) and 400 for a `curation` run with no edit pending. The pipeline's poller claims the oldest queued one with `POST pipeline/runs/claim/` (`running`, or for `curation` `superseded` when a nightly run already applied every edit; 204 when none), reports `stage`, `stageCurrent`/`stageTotal` and final `status` (`succeeded`/`failed`/`cancelled`, with `error`) on `PATCH pipeline/runs/<uuid>/`, where every call (an empty body included) is a heartbeat and the response's `cancelRequested` tells the poller to stop. `POST pipeline/runs/<uuid>/cancel/` (admin) cancels a queued request outright or flags a running one. A running request with no heartbeat for 30 minutes (`PIPELINE_RUN_HEARTBEAT_TIMEOUT_MINUTES`) becomes `expired`, checked on create, latest, claim, PATCH and cancel, so a dead run no longer blocks the queue. `GET pipeline/runs/latest/` returns the newest request (204 when none). New `PipelineRunRequest` model whose partial unique constraint allows one active request (migrations `0046`, `0047`). `curation/status/`'s `pendingCount` now comes from `CurationSyncState.pending_count`, shared with these endpoints. Covered by integration tests.

## [12.1.0] - 2026-10-09

### Changed

- Bumped `the-music-tree-genre-kit` to v0.40.0: drops the unused `(user, title)` index on tracks (`DROP INDEX CONCURRENTLY`, runs at container start). The longest stored title sat 3 bytes under the btree row limit, so a longer one would have failed the whole nightly songs merge. Deploy outside the nightly merge window, or the migration waits for the merge to finish.

### Improved

- The song import merge sets genre-playlist positions when it inserts rels instead of updating every new rel afterwards, so it no longer rewrites each new rel row or re-runs its foreign-key checks (about 25% faster on a re-import in a 100k-song benchmark).

## [12.0.0] - 2026-10-09

### Breaking

- `library/youtube/songs/import/` is removed. Songs now load through a staged import run: `POST library/youtube/songs/import-runs/` returns `{"runId"}` (and abandons any earlier uncommitted run), `PUT …/import-runs/<runId>/parts/<n>/` takes a gzip NDJSON body (`Content-Encoding: gzip`, `Content-Type: application/x-ndjson`, one snake_case song per line) and returns `{"count"}`, and `POST …/import-runs/<runId>/commit/` returns 202 `{"taskId"}`, polled at the unchanged `songs/import/<taskId>/status/`. Pipeline API key or admin only.

**Deploy note**: release together with the infrastructure songs sync switch to import runs and the-music-tree-pipelines chunked Gold song export: the nightly songs sync 404s against this release until it does.

### CI

- The Pytest job runs a Postgres 16 service and the `postgres`-marked tests (`pytest -m postgres --ds=tests.postgres_settings --no-cov`) next to the default SQLite run.
- Deploys: bumped `trigger-coolify-deploy` to v4.4.0 — a Coolify deployment stuck past an hour is cancelled (its build container force-stopped over SSH) instead of blocking every later deploy, and a failed or cancelled deploy posts an alert to the env's Discord status-alerts channel

### Changed

- Track titles and artist names accept up to 2048 characters (were 256), so real MusicBrainz songs (titles up to 1059, artist names up to 1018 characters) import instead of failing part validation. Bumps `the-music-tree-genre-kit` to v0.39.0 (widens the kit `Track.title`) and widens `Artist.name` (migration `0045`).
- `YoutubeTrack.youtube_video_id` is nullable (migration `0044`) so songs with no video are stored; songs with no genre are stored with a null genre and no playlist rels. `library/youtube/` lists only tracks with both a video and a genre.
- genre-kit bumped to `v0.38.0`, which drops the seed-song import now owned by grow.
- django-q2 task timeout raised to 4h (retry 15000s): a 1M-song merge commits in about 10 minutes on local Postgres, and a full sync carries about 10M songs.

### Added

- Staged bulk song import (`grow/track/bulk_import/`, migration `0044`): parts are streamed, gunzipped and loaded with Postgres `COPY` into the unlogged `grow_song_import_staging` table, and the commit task merges them in one transaction with set-based SQL: upserts artists, upserts tracks by `musicbrainz_recording_id` (adopting legacy rows by video id), keeps the genre of manually edited tracks, deletes stale unlocked tracks, rebuilds genre playlist rels for tracks whose genre changed, and records an `ImportRun` for pipeline commits. A commit with no staged songs fails instead of deleting the library, and a new run only abandons uncommitted runs, never one whose merge is still queued. Scales to millions of songs instead of one `save()` per row inside a request. Covered by Postgres-marked integration tests; the perf seed uses the new protocol.
- `YoutubeTrack.musicbrainz_recording_id` (migration `0043`): the MusicBrainz recording MBID, unique and nullable (hand-made tracks have none), returned as `musicbrainzRecordingId` on youtube track list and detail responses. Covered by integration tests.

### Fixed

- The songs merge inserts new tracks, YouTube tracks and track-artist rows in `track_id` order, so their primary key and `track_id` indexes fill sequentially instead of evicting a random index page per row. Profiling a 30.9M-song staging merge showed most of its time went to that eviction and WAL flushing.
- Request bodies up to 20 MiB are accepted (`DATA_UPLOAD_MAX_MEMORY_SIZE`). The pipeline's `library/youtube/songs/import/` payload grew past Django's 2.5 MiB default once it carried `musicbrainz_recording_id` (2.8 MB at 11,160 songs), and Django rejected it with a bare 400 before reaching the view, failing the daily staging sync.
- Curation writes are serialized with a Postgres advisory lock. Before, two concurrent rules (e.g. `a over b` and `b over a`) could each pass the cycle or list-exclusivity check without seeing the other and save an invalid state.
- Migration `0035` seeds from a frozen JSON snapshot instead of the current registry and seed CSVs, so later list changes can no longer break migrating a fresh database.

## [11.4.0] - 2026-10-07

### Added

- `genre_precedence` curation list (source `musicbrainz`, consumed by the pipeline's musicbrainz Silver `5_songs`): `(musicbrainz_genre_name, over_musicbrainz_genre_name, reason)`, the first, more precise MusicBrainz genre winning over the second on a recording carrying both. Both names must be lowercase, free of leading or trailing whitespace, and differ, and a rule closing a precedence cycle (reversing an existing rule, or a longer chain such as a over b, b over c, c over a) is rejected with a 400 naming the cycle, on create, patch and CSV import alike, since either fails the pipeline's daily run. Migration `0042` seeds 50 rules (e.g. ska over reggae, pop rock over pop) on existing databases too, inlined so it doesn't break if the list is later renamed or its seed CSV removed. Covered by integration tests.

## [11.3.0] - 2026-10-06

### Added

- Pipeline import history for the admin freshness page (`ImportRun`, migration `0041`): every `X-API-Key` canonical/regional `genres/tree/import/` (node count, written in the import's transaction so a failed import records nothing) and `library/youtube/songs/import/` (imported and skipped counts, written by the async task) records a run; admin imports don't. `POST pipeline/imports/unresolved-genre-tags/` (pipeline key or admin) records the pipeline's unresolved genre tag count. `GET pipeline/imports/latest/` (newest run per kind) and `GET pipeline/imports/?kind=` (paginated, newest first) are admin only. Covered by integration tests.
- `isUnacceptedRoot` on every criteria playlist output (`genre-playlists/tree/` and the genre/tag/criteria playlist lists): `true` only for a genre playlist whose genre is an import-created root still awaiting admin acceptance, `false` for everything else (accepted genres, tags, Genreless/Tagless); only the root itself is flagged, so consumers hide its subtree via each row's `root`. Accepting a root already bumps the tree cache token. Covered by integration tests.

## [11.2.0] - 2026-10-04

### Added

- `YoutubeTrack.youtube_unplayable_reason` (nullable; `not_found`, `not_embeddable`, `private`, `not_processed`, `region_whitelisted`; migration `0040`), set by the pipeline songs import from each entry's `youtubeUnplayableReason` (an omitted key clears the flag) and returned as `youtubeUnplayableReason` on every YouTube track output (`null` = playable), so the frontend can grey out videos YouTube won't play. Genre-kit 0.35.2 → 0.36.0. Covered by integration tests.

## [11.1.0] - 2026-10-03

### Added

- `GET genre-playlists/tree/?treeName=`: the whole canonical or regional genre tree in one unpaginated response, cached in Redis for 7 days (new `CACHES` setting, needs `REDIS_URL`) and keyed on a version token that Postgres statement-level triggers regenerate on every write to a table the tree serializes (`GenreTreeVersion` singleton, migration `0039`). Recording a play no longer bumps `updated_on` (it increments `play_count` with a queryset update) so plays don't invalidate the tree; the playlist table's trigger only fires on updates to columns the tree reads. The cache key and `ETag` include `GIT_COMMIT`, and an unreachable Redis is logged and bypassed rather than failing the request. Responses carry an `ETag`, and `If-None-Match` returns 304. Covered by integration tests, query budgets (cold 4, warm 1, not-modified 1) and latency SLOs.
- `GET curation/status/` (admin): `appliedExportOn` (the pipeline export the canonical tree was last built from) and `pendingCount` (canonical curation entries created, edited or deleted since). The pipeline's `curation/export/` records its time and its canonical `genres/tree/import/` marks that export applied (new `CurationSyncState` singleton, migration `0038`). Covered by integration tests.
- `GET curation/history/` (admin): canonical curation edits newest first, filterable by `list`, `entry` uuid or `item_id`, each with its entry uuid and the editor pseudo (`null` for the pipeline). Curation history snapshots now carry `list_name`; migration `0037` backfills it for entries still alive. Covered by integration tests.
- Curation API, for the admin editor: `GET curation/lists/` returns each list's entry `count`; `GET curation/<list>/entries/` accepts `?q=` (case-insensitive match on key, values, reason, or the name of the canonical genre whose QID is the key) and `?ordering=key|-updated_on` (most recently edited or created first), and returns a `labels` map (QID → canonical genre name) for every item-id column on the page. Covered by integration tests.
- `GET curation/rules/?item_id=`: every canonical curation entry referencing an item, across lists (as the key, as part of a composite key, or as an item-id value), with the same `labels` map. Genres now expose `wikidataId` and accept a `?wikidata_id=` filter. Covered by integration tests.

### Fixed

- `scripts/restore-prod-db.sh` drops and recreates the local `public` schema before `pg_restore`. It reads the whole dump first, so a corrupt download fails before the local database is wiped. Tables created by local migrations that prod hasn't run yet were surviving the restore, so `migrate` then failed with `relation … already exists`.
- Stable pagination order for list endpoints: rows sharing `created_on` no longer repeat or vanish across pages (genre-kit 0.35.2 → api-kit 0.9.1 adds a `pk` tie-breaker to the default ordering; the playlist name/type filter does the same).

## [11.0.0] - 2026-10-01

### Added

- Curation domain: the pipelines' 18 hand-edited `manual_*.csv` lists now live in the API as `CurationEntry` rows (registry in `grow/curation/lists.py`). Admin CRUD on `curation/{list}/entries/`, `curation/lists/`, and `curation/export/` (pipeline key or admin) returning every list as CSV-ready rows. Rows are validated (columns, QIDs, booleans, unique key, mutual exclusivity of theme/technique/out-of-scope/duplicate lists) and every write records a `HistoryEntry` (new `updated` action). Migration `0035` seeds from the vendored CSVs when the table is empty; `manage.py import_curation_csvs <dir>` upserts from a directory. Tests cover auth, CRUD, validation, history, export shape and the seed round trip.
- Admin edits of wikidata-backed genres now also upsert a curation rule keyed by the genre's `wikidataId`, so the pipeline reproduces them instead of only skipping the locked row: rename → `label_overrides`, canonical reparent → `main_parent` (`exclude_other_parents`), root acceptance → `accepted_canonical_roots`, exclusion → `<category>_genres`, each with reason `grow admin edit by <pseudo>` and through the same validation as the curation API. Reparents no list expresses (to a root, under an app-created genre, or in the regional tree) return 400. App-created genres (no `wikidataId`) and synthetic `LOCAL:` genres keep lock-only edits. Migration `0036` converts existing locked or excluded genres into rules from their admin history trail (exclusions, whose category was never recorded, go to `out_of_scope_genres`); locks stay. Tests cover each mapping, the 400s, and the migration's idempotence.

### Changed

- **Breaking**: reparenting a wikidata genre to a root, under an app-created genre, from or to an excluded genre, or anywhere in the regional tree now returns 400 instead of succeeding, since no curation rule can express it.
- **Breaking**: excluding a wikidata genre that a `main_parent` or `regional_overrides` rule moves, or moves another item under, now returns 400 naming that rule.
- **Breaking**: `POST genres/{uuid}/exclude/` requires `{"category": "theme"|"technique"|"out_of_scope"|"duplicate"}`; a missing or unknown category returns 400.

### Fixed

- Docker builds pin `ghcr.io/astral-sh/uv` to `0.11` instead of `latest`: the 2026-09-29 amd64 `latest` image ships a non-executable `/uv`, so `uv sync` failed with `Exec format error`.
- `curation/` `POST`/`PATCH` with a non-object JSON body return 400 instead of 500.
- Curation item ids are matched in full (`re.fullmatch`, ASCII `[0-9]`): a trailing newline or non-ASCII digits are rejected.
- A curation key longer than 512 characters returns 400 instead of a database error.
- `import_curation_csvs` updates now record an `updated` history entry and touch `updated_on`; unchanged rows are skipped and counted (`N created, N updated, N unchanged`).

## [10.0.0] - 2026-09-30

### Changed

- **Breaking**: a genre's tree is now named by `treeName` (`canonical` or `regional`) instead of the `allowsMultiplePrimaryParents` flag. Tree import payloads must carry `treeName`; `GET {genres|tags}/tree/` requires `?treeName=`; `genre-playlists/` filters with `?treeName=` (`canonical` keeps the Genreless playlist) instead of `?allows_multiple_primary_parents=`. Unknown values return 400. Migration `0033` maps `allows_multiple_primary_parents=True` to `regional`. Perf fixtures refreshed to the new payload shape. Bumps genre-kit to v0.35.1 (api-kit v0.9.0). Tests cover the migration, both filters, and the 400s.
- **Breaking**: `genres/` `?hasNameConflict=` and `?isUnacceptedRoot=` accept only `true`/`false`/`1`/`0`; anything else returns 400 `invalid_filter` instead of being ignored.
- **Breaking**: history responses (`GET {genres|youtube-tracks}/{uuid}/history/`) drop `actorEmail` for `actorPseudo` (the admin's public pseudo, `null` for pipeline changes) and are now ordered newest first. `HistoryEntry.actor_email` becomes an `actor` FK to `User`; migration `0032` maps existing emails to their `User` and fails if any email has no match. Tests cover the payload, ordering, the migration mapping and the new command.

### Added

- `UserProfile` model (`pseudo`, unique) and the `set_user_pseudo <email> <pseudo>` management command (refuses a pseudo already taken).

**Deploy note**: merge and deploy together with the-music-tree-pipelines PR #131 (gold exports `treeName`): the nightly tree import 400s against this release until it does.

**Deploy note**: after migrating, run `manage.py set_user_pseudo <admin-email> <pseudo>` for every admin with history entries. Until then, history endpoints listing their entries return 500.

## [9.0.0] - 2026-09-30

### Changed

- The Docker image is now a multi-stage build on `python:3.14-slim-bookworm`: 244 MB on disk instead of 1.17 GB. It keeps `curl`, which Coolify's own healthcheck runs inside the container. uv and git stay in the `builder` stage, which `docker-compose.override.yml` now targets for local dev. Added a `.dockerignore`.

### Removed

- **Breaking**: playlist detail responses (`GET {playlists|genre-playlists|tag-playlists|manual-playlists}/{uuid}/`) no longer include `trackPlaylistRelations`; read tracks from the paged `{uuid}/tracks/` endpoint. The largest genre's detail drops from ~5 s to tens of ms (2 queries); detail query budgets and latency SLOs tightened accordingly. The `youtubeVideoId` regression test now covers the tracks endpoint.

### Added

- `genre-playlists/` list accepts `?allows_multiple_primary_parents=` to pick one genre tree. `false` returns only the canonical tree. Without it, the regional tree's ~630 genres that have no regional parent show up as extra roots. Test included.
- Bruno `genre-playlist-tracks` request.
- GET responses now carry an `ETag` and answer a matching `If-None-Match` with `304 Not Modified` (Django `ConditionalGetMiddleware`), so clients revalidating the genre tree skip re-downloading it. The query and serialization still run; only the transfer is saved.

## [8.3.3] - 2026-09-29

### Fixed

- **`/health/` `commit` on image-based deploys**: Coolify sets `SOURCE_COMMIT=HEAD` at runtime for apps deployed from a registry image, so `commit` reported `HEAD`. The build workflow now bakes the commit SHA into the image as `GIT_COMMIT` (Dockerfile build arg), which the settings read instead of `SOURCE_COMMIT`.
- **Build tag races**: `build-and-deploy.yml` now serializes runs per branch (workflow-level concurrency), so a slower older build can no longer overwrite a newer `:staging`/`:prod` tag.

## [8.3.2] - 2026-09-29

### Added

- Manual `workflow_dispatch` trigger on `build-and-deploy.yml`, to rebuild and redeploy a branch's image when a push run didn't fire.

## [8.3.1] - 2026-09-28

### Added

- `build-and-deploy.yml` workflow: on push to `develop`/`main`, builds the Docker image on GitHub-hosted runners and pushes it to GHCR (`ghcr.io/behindthemusictree/gtmt-api`, tags `staging`/`prod` plus `sha-<short>`), then triggers the Coolify deploys of `gtmt-api` and its `worker`, moving image builds off the VPS.
- `scripts/restore-prod-db.sh`: restore the latest prod backup from R2 into the local Docker Compose DB.

## [8.3.0] - 2026-09-28

### Added

- Unaccepted root genres: the tree import copies each node's optional `isUnacceptedRoot` onto the genre (recomputed for unlocked rows), so the pipeline can emit a canonical root it hasn't accepted instead of failing. `GET /v1/genres/unaccepted-roots/` lists them (uuid, name, `wikidataId`, …, ordered by name); `POST /v1/genres/unaccepted-roots/accept/` (`{"genres": [{"uuid": ...}]}`, admin only, 204) unflags and locks them and records a `root_accepted` history entry. An admin reparent also clears the flag. Genres expose `isUnacceptedRoot` and filter on `?is_unaccepted_root=`. Tests included.

### Changed

- Upgraded `the-music-tree-genre-kit` to v0.34.0 (adds `Genre.is_unaccepted_root`, migration `0030_genre_is_unaccepted_root`).

## [8.2.0] - 2026-09-27

### Added

- `GET /v1/{playlists,genre-playlists,tag-playlists,manual-playlists}/{uuid}/tracks/`: a paginated, position-ordered page of a playlist's tracks, without each track's nested `playlists`. The largest genre's first 100 tracks load in about 60 ms, against about 4.5 s for the full detail. Query budget and latency SLO included.

### Changed

- Upgraded `the-music-tree-genre-kit` to v0.33.0: a playlist can no longer hold the same track twice, and positions stay unique across song re-imports. Its migration deletes duplicate playlist-track rows (keeping the lowest position) and renumbers positions 1..n per playlist; it cannot be reversed.
- Playlist detail `tracksCount` now counts distinct tracks, like the lists.
- `/v1/plays/` (list, retrieve and create) returns `content` at minimum depth (uuid plus name or title) instead of the full playlist or track, and the list runs a fixed number of queries. No client reads plays' nested content.
- Tests now run with the production camelCase parser and renderer, so they exercise the real wire format.

## [8.1.0] - 2026-09-27

### Added

- Performance gates. Query budgets per endpoint run in `pytest`. Latency SLOs run in the new CI job `Perf`, on Postgres, seeded from a pinned snapshot of the prod pipeline's Gold exports. See README "Performance".

### Changed

- Upgraded `the-music-tree-genre-kit` to v0.32.1, and `the-music-tree-api-kit` to v0.8.0 through it.

### Fixed

- `GET /v1/playlists/`, `GET /v1/genres/`, and the playlist and genre-playlist detail endpoints ran queries per row or per track. Each serializer now declares what it loads, so every endpoint runs a fixed number of queries. The largest genre's detail went from 9,000 queries and about 165 s to 6 queries and about 5 s. The playlist list went from 503 queries and 2.6 s to 2 queries and 47 ms.

## [8.0.0] - 2026-09-27

### Added

- `GET /v1/genres/{uuid}/overview/` (and `/v1/tags/{uuid}/overview/`): a lean criteria payload with only `uuid`, `name`, `summary`, `side` and `essentialTracks`, for views that don't need the full detail response (tracks, lineage, children, playlist). It runs a fixed number of queries however many essential tracks the genre has; tests guard the field set, the 404 and the query count.

### Changed

- Upgraded `the-music-tree-genre-kit` to v0.31.0. Track archiving now belongs to hear only, and the kit migration drops the unused `archived` column from the shared track table. Every grow track had `archived = false`.

### Removed

- `tracksArchivedCount` from the artist, album, playlist, genre-playlist and genre detail responses, and `archived` from YouTube track responses.

### Fixed

- `GET /v1/genre-playlists/` ran several queries per row, so large pages timed out behind the proxy with a 502. The list now runs a fixed number of queries whatever the page size, and a query-count test guards against regressions.

## [7.2.0] - 2026-09-26

### Added

- Genre name conflicts can now be reviewed as groups. `GET /v1/genres/name-conflicts/` groups each flagged genre with the genres that share its base name. With `POST /v1/genres/name-conflicts/validate/`, an admin saves the group's final names in one step: unchanged flagged genres are marked as reviewed and locked, and a clashing name returns a 400 on that genre's uuid, with nothing saved.

## [7.1.0] - 2026-09-26

### Added

- Genre name conflicts no longer fail the tree import. When a genre's name is already taken, case-insensitively, by a genre with a different Wikidata ID, it is imported as `"<name> (<wikidata_id>)"` and flagged with `hasNameConflict`. The new `GET /v1/genres/?hasNameConflict=true` filter lists these genres for admin review. An admin rename clears the flag and locks the name against later imports. Upgraded `the-music-tree-genre-kit` to v0.30.0.

## [7.0.0] - 2026-09-26

### Changed

- **Breaking:** upgraded `the-music-tree-genre-kit` from v0.27.0 to v0.29.0 (multi-parent criteria).
  - `GET /v1/{genres,tags}/tree/` now requires the `allowsMultiplePrimaryParents` query param; omitting it returns 400.
  - Tree import payloads must carry `allowsMultiplePrimaryParents`, and every genre node must have a Wikidata `id` (`Q<n>`).
  - Tree output now includes `allowsMultiplePrimaryParents`, `primaryParents`, and `secondaryParents`.
  - A tree import only deletes pipeline-sourced, non-manually-edited genres. It is refused (400) when it would delete
    more than `CRITERIA_TREE_IMPORT_STALE_DELETE_MAX_FRACTION` (0.5) of them.
- Criteria names are now unique case-insensitively.
  - Migration `0025` adds the multi-parent fields plus genre `source`/`last_seen_run`.
  - Migration `0026` backfills `source`: `admin` for manually edited rows, `pipeline` for other ownerless or
    Wikidata-backed rows. Legacy ownerless genres imported without an id (NULL `wikidata_id`) are kept; genre-kit
    0.29.1's import adopts them by name and sets their `wikidata_id`.
  - Migration `0027` adds the constraints and fails on any remaining conflict. No DB constraint on genre
    `wikidata_id`: `user` lives on the parent `Criteria` table (MTI, `models.E016`), which crashed the staging
    `migrate`; the keyed import matches by `wikidata_id` instead. A test now runs the database system checks.
  - Covered by tree, import, and migration tests.
- Bumped `the-music-tree-genre-kit` to v0.29.3: the songs import batches playlist moves for re-genred tracks
  instead of shifting positions one track at a time (staging import timed out at the 1800s django-q limit).
- Bumped `the-music-tree-genre-kit` to v0.29.4: the tree import rebuilds genre lineage in one batch instead of
  per-row queries (staging's canonical tree import took >120s and hit the gunicorn timeout; now ~13s).

## [6.0.0] - 2026-09-25

### Added

- Admin edits to genres and songs now win over the next pipeline sync: an admin rename, reparent, or
  re-tag locks that field against the daily rebuild, and `POST /v1/genres/{id}/exclude/` soft-removes
  a Wikidata-backed genre without it reappearing on the next import.
- `GET /v1/genres/{id}/history/` and `GET /v1/library/youtube/songs/{id}/history/` return each
  genre's/song's actor+timestamp+action edit history.

### Changed

- Reference data no longer belongs to a "system user": genres, tags, playlists, tracks, artists, albums, plays,
  and history rows are now canonical rows with no owner (`user IS NULL`), readable by everyone. Migration
  `0024_ownerless_reference_data` moves the system user's rows to `user IS NULL` and deletes the system user.
  Criteria names are unique among canonical rows, and per user among personal rows. Covered by new permission,
  ownership, and migration tests.
- Google sign-in now resolves to a real `User` keyed by the account's `sub` (created on first sign-in); the
  pipeline API key resolves to a row-less service principal. Neither owns reference data.
- The default DRF permission is now `IsAdminOrReadOnly` instead of `IsAuthenticated`.
- Bumped `the-music-tree-genre-kit` pin to `v0.26.0` (nullable `user` on `Track`/`Playlist`/`TrackPlaylistRel`,
  and `the-music-tree-api-kit` `v0.7.0`'s `get_owner` hook).

### Removed

- `SYSTEM_USERNAME` setting and environment variable, `get_system_user`, and the `post_save` signal that
  bootstrapped criteria-less playlists per user.
- `POST /v1/genres/tree/load-seed/` and `POST /v1/library/youtube/songs/load-seed/`, the bundled
  `grow/data/seed_genre_tree.json` fixture, and the `DATA_DIR` setting. Genre data now comes only from the
  pipeline import (`tree/import/`, `songs/import/`) and admin edits. Bumped `the-music-tree-genre-kit` pin to
  `v0.27.0`, which drops the seed mixins. Load-seed tests removed.

## [5.0.0] - 2026-09-24

### Removed

- **BREAKING:** the deprecated `/v0/` URL namespace and its `Deprecation`/`Sunset` headers middleware
  are removed. All endpoints are served under `/v1/` only; `/v0/` requests now return 404.

## [4.0.0] - 2026-09-24

### Changed

- **BREAKING:** the API key env var is renamed from `GROW_API_KEY` to `PIPELINE_API_KEY`. The key
  now only authorizes the pipeline import endpoints, and the pipelines are its only consumer. There
  is no fallback to the old name: deployments must set `PIPELINE_API_KEY` before upgrading.

## [3.0.0] - 2026-09-24

### Added

- **Google sign-in for the admin**: requests can authenticate with `Authorization: Bearer <Google ID token>`, verified against `GOOGLE_OAUTH_CLIENT_ID`. The account whose `sub` matches `ADMIN_GOOGLE_SUB` gets the `admin` role and can write; any other verified Google account is a read-only `viewer` (writes return 403 `permission_denied`). Invalid or expired tokens return 401 `invalid_token`. Google's signing certs are cached per their `Cache-Control` max-age, and if Google can't be reached, the request returns 503 `auth_provider_unavailable` instead of a 500. Both env vars are required.
- `GET /v1/auth/me/` returns the caller's `{"role", "email"}`, or 401 `authentication_required` when anonymous.
- **Stable `v1` URL namespace**: the API is served under `/v1/`, a fixed constant instead of the major of `APP_VERSION`, so a release version bump no longer changes every URL. `/health/` now reports `version` from `pyproject.toml` and `commit` from the `SOURCE_COMMIT` env var Coolify injects at runtime.

### Changed

- The `X-API-Key` now authenticates as the `pipeline` role and can only write to the nightly pipeline's import endpoints (`genres/tree/import/`, `library/youtube/songs/import/`); any other write with the key returns 403 `permission_denied`. The admin's Google token can still call the imports too. The key is now compared in constant time.

### Deprecated

- `/v0/` stays as an alias of `/v1/` until it's removed; its responses carry `Deprecation` (RFC 9745) and `Sunset: Thu, 24 Dec 2026 00:00:00 GMT` (RFC 8594) headers.

### Removed

- The `APP_VERSION` env var and Docker build arg; the version is read from `pyproject.toml`.

## [2.0.1] - 2026-09-23

### Fixed

- **The django-q2 worker could never pass a deploy**: it reuses this image with `qcluster` as its process, but the image's `HEALTHCHECK` only probed the API's `/health/` endpoint, which the worker doesn't serve. Coolify waits on a Dockerfile `HEALTHCHECK` even when its own healthcheck is disabled, so every worker deploy would have failed. The healthcheck now passes while `qcluster` is running and still probes `/health/` in the API container.

## [2.0.0] - 2026-09-23

### Added

- Local knowledge-graph tooling (`graphify`) wired up for this repo, with a post-commit hook to keep the graph current. Output is gitignored, dev-only. Claude Code is now instructed (CLAUDE.md + `.claude/settings.json` hooks) to query the graph before raw file searches.
- `GET songs/import/<task_id>/status/` endpoint to poll the status of an in-progress song import (`pending`/`success`/`failed`).

### Changed

- `CONTRIBUTING.md`/`CLAUDE.md` branch-prefix conventions aligned to canonical Gitflow (`feature/`, `release/`, `hotfix/` only), dropping the non-standard `fix/`/`chore/` prefixes.
- **Breaking:** `POST songs/import/` now enqueues the import as a background task and returns `202 Accepted` with `{"task_id": ...}` instead of blocking until the import completes and returning `201`. Callers must poll the new status endpoint for completion. Requires a `REDIS_URL` env var (django-q2's Redis broker) in every environment running this app.

### Fixed

- `CONTRIBUTING.md`/`CLAUDE.md` referenced a nonexistent `.github/workflows/test.yml` as the CI workflow — the actual file is `validate.yml`.
- Bumped `the-music-tree-genre-kit` to `v0.23.4`, which batches `import_seed_songs`'s per-song
  artist M2M writes into a single `bulk_create`. Reduces one of the O(n) costs pushing
  `/songs/import` toward the gunicorn/Cloudflare request timeout on large imports.

## [1.2.0] - 2026-09-22

### Fixed

- **`genre-tree/import/` 500s on a partial reimport that adds a new node under an already-existing root**: staging's daily gold-export sync hit this via `grow-the-music-tree-pipelines`' `sync_to_grow` step. Fixed at the source by bumping `the-music-tree-genre-kit` to `v0.23.3`, which falls back to a DB lookup for a new criteria's parent/root when it predates the current reimport batch instead of assuming it's always present, raising `KeyError`.

### Added

- `Genre` gained a nullable `wikidata_id` field (Wikidata QID, e.g. `"Q9778"`), added via `grow/migrations/0020_genre_wikidata_id.py`.

### Fixed

- **Staging deploys of `develop` crash-looped since `wikidata_id` landed**: `Genre.Meta` carried a `unique_wikidata_id_per_user` constraint over `(wikidata_id, user)`, but `user` lives on the parent `Criteria` table (multi-table inheritance), not on `Genre`'s own table — Django's `models.E016` check rejects a constraint over a non-local field. `manage.py check`/`pytest` never run with `--database`, so CI never caught it; `manage.py migrate` does, so every deploy since (both attempts, `2026-09-18` and this session's) failed its healthcheck and rolled back, leaving staging on stale code. Per-user uniqueness on `wikidata_id` is still enforced in practice by `import_criteria_tree`'s `filter(user=user, wikidata_id__in=...)` match-by-QID query; dropped the unenforceable DB constraint (and the now-dead `AddConstraint` op in `0020_genre_wikidata_id.py`, which had never successfully applied anywhere) rather than working around Django's MTI restriction.

### Fixed

- **`genre-list/tree/import/` 500s when re-importing over genres still referenced by tracks**: `GenreViewSet.import_tree` deletes genres dropped from the incoming tree, but `YoutubeTrack.genre` is `on_delete=DO_NOTHING`, so re-importing after any earlier `tree/import/` or song import that left tracks pointing at a now-removed genre raised an unhandled `IntegrityError` (surfaced as a generic 500). Fixed at the source by bumping `the-music-tree-genre-kit` to `v0.23.2` (see below), which reparents affected tracks instead of raw-bulk-deleting the stale genre row out from under them; `import_tree`/`load_seed_tree` no longer need to pre-clear the requesting user's tracks as a workaround. Renamed `test_import_deletes_genre_still_referenced_by_a_track` to `test_import_reparents_track_off_a_genre_deleted_by_the_reimport` (`tests/integration/criteria/tree/import/test_overwrite.py`) to match the corrected behavior.

### Changed

- Bumped `the-music-tree-genre-kit` to `v0.23.2`: `import_criteria_tree`'s stale-genre deletions now reparent affected tracks (up to the nearest surviving ancestor, or null for a deleted root) instead of raw-bulk-deleting rows a track may still reference.
- Bumped `the-music-tree-genre-kit` to `v0.23.1`: tree-import nodes may now carry an optional `id` (Wikidata QID); `import_criteria_tree` matches incoming nodes against existing rows by `wikidataId` instead of always deleting and recreating the whole tree. Existing genres with no `wikidataId` are never touched by import/load-seed. `v0.23.1` fixes the idempotency gap in `v0.23.0` where id-less nodes were always recreated instead of matched, and the `IntegrityError` handling that only matched Postgres-formatted error text.
- `scripts/start-server.sh` now starts Gunicorn with `--timeout 120` and `--workers 2` (both overridable via `GUNICORN_TIMEOUT`/`GUNICORN_WORKERS`), replacing the implicit 30s timeout/1 worker defaults that were killing requests behind large imports.
- Bumped `the-music-tree-genre-kit` to `v0.19.0`, which batches `import_criteria_tree`'s ascendant `CriteriaLineageRel` inserts into a single `bulk_create` call instead of one per ancestor per node — no API changes affecting `grow`.
- Bumped `the-music-tree-genre-kit` to `v0.20.0`: `CriteriaManager` now overrides the kit's `_on_bulk_created` hook to call `CriteriaPlaylist.objects.bulk_create_for_criteria(instances)`, bulk-creating one `CriteriaPlaylist` row per criteria node after `import_criteria_tree`'s bulk insert instead of one `.create()` per node.
- Bumped `the-music-tree-genre-kit` to `v0.21.0`, which fixes the tree-import gunicorn worker timeout on deep genre trees: tree-node validation no longer re-validates every descendant subtree once per ancestor level (cost compounded with tree depth, not just node count), and `bulk_create_mti`'s raw insert now issues real multi-row `INSERT` statements instead of one round-trip per row — no API changes affecting `grow`.

### Removed

- Removed the prototype user entirely: `ReadOnlyForPrototypeUser` permission class, `get_prototype_user` helper, and the `seed_prototype_tree` management command are gone; `ApiKeyAuthentication` now only resolves `GROW_API_KEY` to the system user (its `GROW_PROTOTYPE_API_KEY` branch is removed); `GrowModelViewSet.permission_classes` is now just `[AuthenticatedForWritesReturn401]`. `grow/settings.py` no longer requires `PROTOTYPE_USERNAME`/`GROW_PROTOTYPE_API_KEY`. Added `grow/migrations/0019_delete_prototype_user.py`, which deletes the `prototype` user row (cascading via FKs); `grow/migrations/0013_create_prototype_user.py` no longer hard-fails when `PROTOTYPE_USERNAME` is unset, defaulting to `"prototype"` instead, since the row it creates is now immediately removed by `0019` on a fresh database and the env var is no longer required anywhere else.

### Changed

- The required "Mainstream Pop" root genre invariant (see below) now also guards direct `DELETE`/`PUT` on the root via normal Genre CRUD, not just `tree/import`/`tree/load-seed`: deleting the root, renaming it away, or reparenting it out from under `parent=None` now fails with a `dependency_missing` field error and rolls back. `GenreManager.REQUIRED_ROOT_GENRE_NAMES` generalizes the single hardcoded name into a set, the extension point for any future required root label (see `ARCHITECTURE.md`).
- Bumped `the-music-tree-genre-kit` to `v0.18.0`, which renames its example-data mixins/routes/fields to "seed" terminology: `GenreExampleTreeMixin`→`GenreSeedTreeMixin`, `SongExampleTreeMixin`→`SongSeedTreeMixin`, `tree/load-example`→`tree/load-seed`, `songs/load-example`→`songs/load-seed`, `import_example_songs`→`import_seed_songs`, `SongExampleFields`→`SongSeedFields`, `SongExampleImportSerializer`→`SongSeedImportSerializer`. Updated all usages in `grow` accordingly (`GenreViewSet`, `YoutubeTrackViewSet`).
- Renamed this repo's own analogous "example" identifiers to match: `GenreViewSet.load_example_tree`→`load_seed_tree`, `on_example_tree_loaded`→`on_seed_tree_loaded`, `example_songs_filename`→`seed_songs_filename`. Renamed the reusable fixture `grow/data/prototype_genre_tree.json`→`grow/data/seed_genre_tree.json`.

### Fixed

- `summary` is now surfaced in `CriteriaDetailedSerializer` output (the `genre-detail`/`tag-detail` endpoints), matching its existing presence in `CriteriaSimpleSerializer`. It had been added to the list serializer alongside the `summary` field itself but never added to the detail serializer's field list.

### Added

- **Dev tooling**: Added a `launch` Claude Code skill (`.claude/skills/launch/`) documenting how to start the app locally via Docker Compose.
- Genre tree writes (`tree/import`, `tree/load-seed`) now require a root genre named "Mainstream Pop"; a missing one fails the request with a `dependency_missing` field error and rolls back the whole write.
- Bumped `the-music-tree-genre-kit` to `v0.17.0`, which removes the constraint that at most one direct child of a root genre criteria may have `side="pop"` — a root may now have zero, one, or several pop children, needed for the pipelines Gold layer's canonical genre tree export to import cleanly.
- Bumped `the-music-tree-genre-kit` to `v0.16.0`, which adds `SongsImportMixin`. `YoutubeTrackViewSet` now mixes it in alongside the existing `SongExampleTreeMixin`, exposing a new `songs/import` (POST) action that accepts an arbitrary flat list of `{"title", "artist", "youtube_video_id", "genre_name"}` entries and replaces the current user's tracks — unlike `songs/load-example`, the payload comes from the request body rather than a bundled fixture file, so any external system (e.g. the pipelines Gold layer) can push a songs list directly.
- Bumped `the-music-tree-genre-kit` to `v0.15.0`, which adds an optional `summary` `TextField` (`null=True, blank=True`) to `AbstractCriteria`, shared by both `Genre` and `Tag` — a short standalone blurb for hover/card UI, distinct from any future detailed-genre-page content. Generated `grow/migrations/0017_criteria_summary.py`. `summary` is now surfaced in `CriteriaSimpleSerializer` output (the `genre-list`/`tag-list`/`genre-playlists`/`tag-playlists` endpoints) automatically via the kit's `build_criteria_simple_serializer`, and mirrored into `grow`'s local `CriteriaOutputFieldKey` enum.
- `Genre.essential_tracks`, a `grow`-local `ManyToManyField` to the track model letting each genre curate its own list of representative tracks, independently of any subgenre's list and independently of `Track.genre` (a track need not be tagged with the genre to be marked essential for it). Generated `grow/migrations/0018_genre_essential_tracks.py`. Surfaced as `essential_tracks` in `CriteriaDetailedSerializer` output via a new `CriteriaEssentialTracksSerializerMixin` (`grow/serializer/model/criteria/output/essential_tracks.py`, resolving to `[]` for non-`Genre` criteria like `Tag`), mirroring the kit's existing `CriteriaSideSerializerMixin` pattern.
- Write support for `essential_tracks` on `genre-list` (POST) and `genre-detail` (PUT), via new `GenrePostSerializer`/`GenrePutSerializer` (`grow/serializer/model/criteria/children/genre/input/`) declaring `essential_tracks` as an unscoped `PrimaryKeyRelatedField(queryset=YoutubeTrack.objects.all(), many=True)`, consistent with the single-tenant architecture. `CriteriaViewSet.__init__` now accepts overridable `create_serializer_class`/`update_serializer_class` params so `GenreViewSet` can inject the Genre-specific serializers while `TagViewSet` keeps the shared `CriteriaPostSerializer`/`CriteriaPutSerializer`. `GenreManager.create()` pops `essential_tracks` before calling `super().create()` (Django's base `create()` can't accept M2M kwargs before the instance has a PK) and applies `.set()` after, wrapped in `@transaction.atomic`; PUT already worked for free via the kit's `BaseManager.update_instance`, which generically applies M2M `.set()` after saving regular fields.

### Changed

- Renamed the `test.yml` GitHub Actions workflow to `validate.yml`.
- Configured the validation workflow to run on pushes to `main` and `develop`, in addition to pull requests targeting these branches.
- Bumped `the-music-tree-genre-kit` to `v0.13.0`. `AbstractCriteria.save()` now rejects setting `side` (`core`/`pop`) on a non-genre criteria, raising `AppValidationException(field_name="side", field_validation_error_code=FieldValidationErrorCode.DEPENDENCY_MISSING)` — previously a `Tag` could silently get a `side` with no error. Added a regression test (`tests/unit/model/criteria/test_criteria.py`) covering this for `Tag`. The kit also switched the `side` model field from `models.CharField` to `the-music-tree-api-kit`'s `AppCharField` (no DRF serializer behavior change, `choices` always forces `ChoiceField`); generated the corresponding `grow/migrations/0015_alter_criteria_side.py`.
- Bumped `the-music-tree-genre-kit` to `v0.14.1`. `CriteriaSimpleSerializer` and `CriteriaDetailedSerializer` now resolve `side` via the kit's `CriteriaSideSerializerMixin` (`the_music_tree_genre_kit.serializer.model.criteria.output.side`) instead of each hand-rolling its own `get_side()` — the kit's `build_criteria_simple_serializer` also mixes this in automatically now, so `CriteriaSimpleSerializer` is just an alias for it. Updated `tests/integration/criteria/tree/load_example/test_load_example.py` to match the real song data the kit's `0.14.1` release replaced its placeholder fixtures with.
- Bumped `the-music-tree-genre-kit` to `v0.14.0` and converted `Genre` from a `Criteria` proxy model into a real multi-table-inheritance (MTI) subtype (`class Genre(AbstractGenreCriteria, Criteria)`), following the kit moving `side` off the shared `AbstractCriteria` base into a new `AbstractGenreCriteria` mixin. `Genre` now owns `side` on its own table (`grow_genre`, linked back to `grow_criteria` via `criteria_ptr`) instead of it living on `Criteria` directly; `Tag` remains a proxy model, unaffected structurally, though `TagManager` now inherits the kit's `AbstractTagManager` for consistency with `GenreManager`. Added a hand-authored migration, `grow/migrations/0016_genre_mti.py`, that creates the new `Genre` table, copies each genre-type `Criteria` row's existing `side` value onto its new `Genre` row, then drops the now-redundant `side` column from `grow_criteria`. Because `Genre` and `Criteria` are now distinct concrete models, an instance's self-referential `parent`/`ascendants` (declared on `Criteria`) no longer compares equal (`==`) to a `Genre` instance sharing the same pk — comparisons needing that must use `.pk` instead; updated the affected assertions in `tests/integration/criteria/tree/test_get.py` and `tests/integration/criteria/tree/import/test_structure.py` accordingly.

### Fixed

- **Genre `side` missing from `genre-playlists/` list responses**: `CriteriaSimpleSerializer.get_side()` and `CriteriaDetailedSerializer.get_side()` read `side` directly off the shared MTI base `Criteria` object, where the field no longer lives since `Genre` became a real MTI subtype (see `[Unreleased]` "Changed" above) — it silently returned `None` via `getattr(obj, "side", None)` for every genre served through a code path that fetches base `Criteria` instances, most notably `CriteriaPlaylistSimpleSerializer.criteria` on the `genre-playlists/` list endpoint. Both `get_side()` methods now resolve `side` via the reverse `.genre` MTI accessor, which safely returns `None` for non-genre criteria (e.g. `Tag`). Added regression tests exercising both serializers directly against a base `Criteria` instance (`tests/unit/serializer/model/criteria/test_simple.py`, `tests/unit/serializer/model/criteria/test_detailed.py`) and an integration test against the real `genre-playlists/` endpoint (`tests/integration/criteria/playlist/test_genre_playlist_list.py`).
- **`CORS_ALLOWED_ORIGIN_REGEXES` env var had no effect**: `grow/settings.py` only ever parsed `CORS_ALLOWED_ORIGINS` (exact-match origins); the regex-based env var was set in infrastructure config but never read into a Django setting, so `django-cors-headers` silently treated it as empty. Every regex-based allowlist entry (Vercel preview deployments, PR-preview subdomains, local dev origins) has been a no-op. Now parsed the same way as `hear-the-music-tree-api`.

## [1.1.0] - 2026-08-28

### Added

- `seed_prototype_tree` management command now requires `--songs-file <path>`, pointing at an externally-supplied JSON file of song entries (never committed to git) instead of a bundled fixture — fails fast if omitted rather than silently falling back to a small default dataset. Removed the now-unused `grow/data/prototype_songs.json`. Reuses the existing `SongExampleImportSerializer` validation and the kit's `import_example_songs`, which was made bulk-efficient in `the-music-tree-genre-kit` `v0.11.0` (single batched genre/artist lookup and `TrackPlaylistRel.bulk_create` instead of per-row queries). Re-pinned `the-music-tree-genre-kit` to `v0.11.0` for this.

### Fixed

- **Container healthchecks rejected with `DisallowedHost`**: `ALLOWED_HOSTS` was built purely from the `ALLOWED_HOSTS` env var, which only carries the externally exposed hostname. Both healthchecks reach the app over loopback — the `HEALTHCHECK` in [`Dockerfile`](Dockerfile) hits `127.0.0.1`, and Coolify's own container healthcheck (not configurable) execs against `localhost` — so Django answered them with a 400 and the container was marked unhealthy, rolling back the deployment. `grow/settings.py` now calls `the-music-tree-api-kit`'s shared `add_loopback_hosts`, appending `127.0.0.1`, `127.0.0.1:<APP_PORT>`, `localhost` and `localhost:<APP_PORT>`. `hear-the-music-tree-api` uses the same helper rather than duplicating the fix. This does not widen the real attack surface — loopback is not externally reachable.
- **`Dockerfile` healthcheck probed the wrong port when `APP_PORT` is unset**: it defaulted to `8001` while [`scripts/start-server.sh`](scripts/start-server.sh) binds gunicorn to `${APP_PORT:-8000}`, so with no `APP_PORT` in the environment (as on Coolify) the probe hit a closed port and failed with `ConnectionRefusedError` regardless of app health. The healthcheck now defaults to `8000`, matching what the server binds. `docker-compose.yml` is unaffected — it sets `APP_PORT` explicitly.

### Changed

- Re-pinned `the-music-tree-genre-kit` to `v0.12.0`, which itself re-pins `the-music-tree-api-kit` to `v0.5.0` (the version adding `add_loopback_hosts`).

## [1.0.0] - 2026-08-27

### Added

- Added a second, read-only "prototype" static-API-key identity alongside the existing system user: `PROTOTYPE_USERNAME`/`GROW_PROTOTYPE_API_KEY` settings, a prototype `User` bootstrapped via migration (with its own criteria-less `CriteriaPlaylist` rows), and enforcement in `ApiKeyAuthentication`/`GrowModelViewSet` so any write attempt authenticated with the prototype key returns `403 Forbidden`. Reads behave identically to the system user.
- New `seed_prototype_tree` management command (re)seeds the prototype user's genre tree and tracks from dedicated fixtures (`grow/data/prototype_genre_tree.json`, `grow/data/prototype_songs.json`), reusing the kit's existing `import_criteria_tree`/`import_example_songs` manager methods and serializers rather than reimplementing the import logic. Re-running the command is safe: it now clears the prototype user's tracks before re-importing the genre tree, working around a real bug the command's own idempotency test surfaced — `Track.genre` is `on_delete=DO_NOTHING`, so a second `import_criteria_tree` call (which wipes and rebuilds the genre tree) leaves existing tracks pointing at now-deleted genre rows, causing an `IntegrityError` on commit. This same failure mode existed in the kit-provided `tree/load-example` endpoint (`GenreViewSet`) on a second call for a user with existing tracks — fixed below.

### Changed

- Expanded `grow/data/prototype_genre_tree.json` (seeded by `seed_prototype_tree`) from ~66 lines / 4 roots to ~1100 nodes across the 8 canonical roots (`Reggae/Dub`, `Electronic`, `Classical`, `Jazz`, `Rock`, `Hip-Hop`, `Disco/Funk`, `Mainstream Pop`), each core root split into a `(core)` branch plus a named pop-crossover branch (`Pop Rock`, `Pop Hip-Hop`, `Pop Funk/Disco`, `EDM`, `Pop Jazz`, `Pop Reggae` — `Classical` has core only, `Mainstream Pop` stays flat) tagged via `"side": "pop"`, giving the frontend wheel-visualization component a much richer demo tree to render. `grow/data/prototype_songs.json`'s `"Boom Bap (core)"` `genre_name` reference updated to `"Boom Bap"` to match the restructured tree.

- `POST tree/load-example` now also (re)seeds the user's example songs, not just the example genre tree: `GenreViewSet.on_example_tree_loaded` loads the bundled `song_example.json` fixture (from `the-music-tree-genre-kit`'s `DATA_DIR`, already reused by this app) through the kit's `SongExampleImportSerializer` and `YoutubeTrack.objects.import_example_songs`. Also added `SongExampleTreeMixin[YoutubeTrack]` to `YoutubeTrackViewSet`, exposing a standalone `POST library/youtube/songs/load-example` action. **Behavior change:** because `import_example_songs` wipes-then-reseeds all of the user's tracks, `tree/load-example` now deletes the user's entire `YoutubeTrack` library on every call, not just genre associations as before (the old `YoutubeTrack.objects.filter(user=...).update(genre=None)` reset is removed as redundant).

- Internal refactor, no API change: `CriteriaDetailedSerializer`'s `tracks`/`tracks_count`/`tracks_archived_count` fields and `CriteriaPlaylistMinimumSerializer` now source their DRF field/serializer definitions from `the-music-tree-genre-kit`'s new `build_criteria_detailed_tracks_fields`/`build_criteria_playlist_minimum_serializer` builders instead of hand-duplicating them, now that both are backed by the kit's shared `TrackMixin`/`CriteriaPlaylist`.
- Re-pinned `the-music-tree-genre-kit` to `v0.9.0`, which adds the `build_criteria_detailed_tracks_fields`/`build_criteria_playlist_minimum_serializer` builders this refactor adopts.
- Bumped `the-music-tree-genre-kit` to `v0.10.0`, which renames the bundled `genre_example_tree.json`'s top-level `"Pop"` root to `"Mainstream Pop"` — needed by a frontend wheel-visualization component that requires a root with that exact name.
- Updated `grow/data/prototype_genre_tree.json` (seeded by `seed_prototype_tree`) to satisfy the same frontend wheel-visualization component's requirements: added a `"Mainstream Pop"` root with an illustrative subtree, and tagged one direct child of each of the other three roots (`Techno`, `Metal`, `Trap`) with `"side": "pop"` so every non-`Mainstream Pop` root has at most one untagged ("core") direct child, renaming that remaining child to make the core/pop split explicit (`House` → `House (core)`, `Alternative Rock` → `Alternative Rock (core)`, `Boom Bap` → `Boom Bap (core)`). `grow/data/prototype_songs.json`'s `"Boom Bap"` `genre_name` reference updated to match.

### Fixed

- Fixed `youtube_video_id` serializing as `null` in `track_playlist_relations[*].track` on `GET genre-playlists/{uuid}/` (and the equivalent `tag-playlists`/`criteria-playlists` detail endpoints): `TrackPlaylistRelWithoutPlaylist.get_track()` serialized the base `Track`/`KitTrack` instance through `YoutubeTrackDetailedSerializer` instead of downcasting via `.youtubetrack`, so DRF silently rendered youtube-only fields as `null`. Now downcasts explicitly, with `select_related`/`prefetch_related` added to the affected viewsets to avoid an N+1 from the extra join. `YoutubeTrack.youtube_video_id` is also now a required, non-nullable field (migration `0014_alter_youtubetrack_youtube_video_id`) — no existing rows had a null value, so no data backfill was needed. Added a regression test hitting the live endpoint.

- Fixed `GET genre-playlists/{uuid}/` (and the equivalent `tag-playlists`/`criteria-playlists` detail endpoints) raising a `500` on every call: `CriteriaPlaylistDetailedSerializer.tracks_archived_count` declared a `source=` matching its own field name, which DRF rejects with an `AssertionError` as soon as the serializer's `.fields` are accessed — the same redundant-`source=` bug already fixed elsewhere for `ArtistSimpleSerializer`/`ArtistDetailedSerializer`/`AlbumDetailedSerializer`. Added a regression test hitting the live endpoint.

- Fixed `POST tree/load-example` (`GenreViewSet`) raising an `IntegrityError` on a second call for a user with existing tracks: `Track.genre` is `on_delete=DO_NOTHING`, so the kit's `load_example_tree` action wiping and rebuilding the genre tree left existing tracks pointing at now-deleted genre rows, and the deferred FK violation only surfaced at commit (masked by the custom exception handler as a generic `500`). `GenreViewSet.load_example_tree` now clears the user's `YoutubeTrack` library before delegating to the kit's mixin, mirroring the identical fix already applied to `seed_prototype_tree` above. `YoutubeTrackViewSet`'s `songs/load-example` action (`SongExampleTreeMixin`) doesn't touch `Genre` at all, so it isn't affected. Added a `TransactionTestCase`-based regression test (`tests/integration/criteria/tree/load_example/test_load_example_idempotent.py`) that calls `tree/load-example` twice and asserts both succeed.

- Fixed `seed_prototype_tree` raising `StringDataRightTruncation` on the songs-import step: `grow/data/prototype_songs.json`'s placeholder `youtube_video_id` values (`PROTO_PLACEHOLDER01`, etc., 19 chars) exceeded the column's `varchar(11)` limit. Shortened to `PROTO_PH_01` etc. (11 chars).

- Fixed `Criteria`'s `side` field (`core`/`pop`, added to `AbstractCriteria` in genre-kit v0.8.0) never appearing in the detailed JSON output: the DB column and migration existed, but grow's hand-maintained `CriteriaOutputFieldKey` enum and `CriteriaDetailedSerializer.Meta.fields` were never updated to include it, so the API silently dropped it. Added `SIDE` to the enum and to the serializer's fields, plus tests asserting `side` round-trips through `CriteriaDetailedSerializer`. This local enum stays a plain duplicate of the kit's rather than being mechanically derived from it — see the investigation notes in the corresponding PR for why.

- Regenerated `uv.lock`, which was never re-run after `pyproject.toml` was repinned to `the-music-tree-genre-kit` v0.7.1 (transitively pulling `the-music-tree-api-kit` v0.3.0): the lock still resolved the old api-kit v0.2.0, which has no `the_music_tree_api_kit.view.middleware` package, so the `HEALTHCHECK`-passing production image built with `uv sync --frozen` crashed every Gunicorn worker on boot with `ModuleNotFoundError` and Coolify rolled back the deploy.
- Added a `HEALTHCHECK` to the Dockerfile: it was missing entirely, so a Coolify deploy of the production image (which has no `curl`/`wget`, unlike `hear-the-music-tree-api`'s image) would report unhealthy. Uses the same `python3 -c "...urllib..."` probe already used by `docker-compose.yml`'s local healthcheck, so no extra package install is needed.
- Fixed `ArtistSimpleSerializer`, `ArtistDetailedSerializer`, and `AlbumDetailedSerializer` raising an `AssertionError` on first use: each declared `tracks_archived_count` with a `source=` matching its own field name, which DRF rejects as redundant. Discovered while adding coverage for `Album`/`Artist`, which were previously untested.
- Fixed `CriteriaPlaylist.DoesNotExist` on deleting a root `Genre` or `Tag`: the catch-all criteria-less `CriteriaPlaylist` row per `(user, type)` that `TrackManager`/`CriteriaPlaylistManager` assume exists was never created. A `post_save` signal now bootstraps it for new users, and a data migration backfills it for existing users.
- Fixed tracks directly attached to a deleted root `Tag` being silently orphaned instead of moved to the criteria-less playlist: `CriteriaManager._on_before_delete` looked up "direct tracks to transfer" via the `Genre`-specific FK-leaf relation, which is always empty for `Tag`. Added regression tests covering root `Genre` deletion, root `Tag` deletion, and a track transitioning to genreless.
- Fixed a startup crash on any database that had already run the original `0001_initial`: that migration file was later hand-edited to rename the local `Playlist` model's index from `playlist_user_uuid_idx` to `grow_playlist_user_uuid_idx`, avoiding a collision with the shared genre-kit's own identically-named index on its `Playlist` table (`0004_playlist`), but the edit only affects fresh databases — staging/production still physically carried the old index name, so `0004_playlist` crashed every Gunicorn worker with a duplicate-index error. A new migration renames the physical index directly (Postgres only, `IF EXISTS`, no Django state change) ahead of `0004_playlist` via `run_before`, regardless of when either database was created.

### Changed

- Re-pinned `the-music-tree-api-kit` to `v0.2.0` and `the-music-tree-genre-kit` to `v0.3.0`; `TrackPlaylistRel`, `TrackPlaylistRelManager`, `CriteriaPlaylist`, and `CriteriaPlaylistManager` are now thin subclasses of the shared kit abstractions, removing near-duplicate logic previously maintained separately from `hear-the-music-tree-api`. No schema or behavioral changes.
- Re-pinned `the-music-tree-genre-kit` to `v0.4.0` and removed `CriteriaManager._get_direct_tracks`/`_on_before_delete`: this orchestration is now hoisted into the kit's `AbstractCriteriaManager`, which fixes the same root-`Tag`-deletion bug generically for any consuming app. `GenreManager._get_direct_tracks` is unchanged. No schema or behavioral changes.
- Re-pinned `the-music-tree-genre-kit` to `v0.5.1`; grow's local `Track` model is retired in favor of the kit's shared `Track` (Django MTI) — `UploadedTrack`/`YoutubeTrack` now inherit it directly. `TrackManager` is a thin subclass of the kit's `AbstractTrackManager`, removing near-duplicate genre-playlist and album/artist orphan-cleanup logic. Data migration copies existing `grow_track` rows into the kit's table under the same PK before dropping grow's local table; both steps are separate migrations so a bad deploy can be halted after the additive step without a destructive rollback. Playlist-membership access (`instance.playlists`, used by the youtube/uploaded track serializers) is reconstructed via a new `TrackConvenienceMixin.playlists` property, since the kit's `Track` intentionally has no `playlists` M2M field. No API-visible behavior change.
- `settings.TRACK_MODEL` now points at `grow.YoutubeTrack` directly instead of the kit's base `Track`. grow has exactly one concrete track type, so `TrackConvenienceMixin.resolve_concrete()` and its disambiguation logic are removed entirely, along with the dead `UploadedTrack` model/table (no live API surface). Serializers and `Play.content`/`content_type` resolution now reference `YoutubeTrack` directly instead of downcasting from the shared base `Track`.
- Added unit tests for `Album`/`AlbumManager`, `ArtistManager`, and `ArtistSimpleSerializer`, raising total coverage from 82.43% to 85.55%, and raised the CI-enforced coverage floor (`pytest-cov`'s `--cov-fail-under`) from 76% to 85% accordingly.
- **Breaking:** re-pinned `the-music-tree-genre-kit` to `v0.7.2` (transitively pulling `the-music-tree-api-kit` v0.4.0) and wired in the shared `CamelToSnakeMiddleware`, plus `djangorestframework-camel-case`'s `CamelCaseJSONRenderer`/`CamelCaseJSONParser` family as `REST_FRAMEWORK`'s default renderer/parser classes. All JSON request/response bodies are now camelCase instead of snake_case, matching `hear-the-music-tree-api`'s existing contract — clients must be updated accordingly.
- Re-pinned `the-music-tree-genre-kit` to `v0.8.0`, which adds a `side` (`core`/`pop`) field to `Criteria`; a migration adds the corresponding `side` column to grow's `Criteria` table.
