# Changelog

## [Unreleased]

- Add the required `placeResolution` (`{status, placeId, reason}` or null) to curation entries (`CurationEntry`, `CurationListRule`, `CurationWrittenEntry`), the public `GET /v1/regions/map/resolve/?id=` operation with the `PlaceResolution` types, and the `place_redirect_conflict` review reason. Responses from earlier servers lack `placeResolution`.
- Breaking: remove `parent` and `primaryParents` from `GenreSimple`, `parent` and `root` from `GenreDetailed`, `root` from `GenreSearchResult` (including the `GenreSearchRoot` exports), and the genre list query's `parent` filter. Use `classificationParents` and `classificationRoot` instead. `SelectionTreeNode` drops `displayParentId` and `rootId`; `SelectionTreeEdge.type` is no longer nullable. The genre PUT still takes `parent`, but placement changes only after the next graph publication; `side: pop` is refused on unpublished genres (#896).
- Add the `song_origins` and `combined_genre_targets` curation lists and require them in the curation export.
- Add `places` (every MusicBrainz and Wikidata place of an artist) to the artist import row types `ArtistImportRow` and `ArtistUploadRow`.
- Add the `identity_languages` curation list and require it in the curation export.

- Add the optional `historicalTileset` and `historicalAttribution` to `RegionMapGraph` and the optional `outlinePeriods` (`[start, end)` year pairs) to `RegionMapGraphRegion`.
- Add the `/v1/reference/` routes (changesets and editions of the reference) with the `ChangesetDetail`, `ChangesetSummary`, `Edition`, `ReferenceError`, `ReferenceChangeset` and `ReferenceEdition` types. The object values of an export keep the fields of their type.
- Breaking: remove the `playlists`, `manual-playlists`, `genre-playlists` and `tag-playlists` operations and schemas, `criteriaPlaylist`, `genrePlaylistUuid` and the song `playlists` field. `ArtistGenreCount` replaces `genrePlaylist` with `genre` (`null` without a genre) and drops `tracksCount`, `genreOnlyTracksCount` and `genreAndSubgenresTracksCount`.
- Breaking for readers of the version 2 region map graph: `RegionMapGraphRegion.kind` adds `district`, and `RegionMapGraphParent.relation` drops `point` (a city takes `political` or `cultural`). A `bbox` of zero width and height is a point drawing, any other box a surface.
- Add the required `pendingGenreCreation` to curation entries (`CurationEntry`, `CurationListRule`, `CurationWrittenEntry`), with the `CurationEntry` type, now used by the entries page and the single entry instead of `CurationRule`. Responses from earlier servers lack it.
- Add the required `placeCheck` (`known`, `pending_addition`, `unverified` or null) to the curation write response `CurationWrittenEntry`, the `AcceptedPlaces` type of the region map import's optional `places.json`, and Grow now reports the `unknown_origin_place` reason (a plain string) in `GET curation/review/`. Responses from earlier servers lack `placeCheck`.
- Add the `@behindthemusictree/grow-api/root-contract.json` export: a versioned snapshot of the official roots of the reference tree (`tmtId`, `name`, `global` or `world` role) with its source revision.
- Add `GET /v1/genres/graph/roots/` with the `ReferenceGraphRoots`, `GenreRoot`, `MissingGenreRoot`, `UnexpectedGenreRoot` and `GenreRootRoleEnum` types: the official roots of the reference tree and their differences with the current graph.
- Breaking for readers of the version 2 region map graph: `RegionMapGraphRegion.kind` is required, and `RegionMapGraphParent` drops `startYear` and `endYear` (a parent link holds while both regions exist).
- Client prereleases are numbered after the planned API version (`.github/api-client-release-plan.json`), not the `0.1.x` line; the manifest `growApi` field records that version and `graphContractVersion`, read from `openapi.yaml`; stable releases carry `dist/contract-map.json` listing the develop commits they include.
- Graph writes require contract 9 (`expression` relations and optional overview `place`). The reference graph response also accepts `LegacyGenreGraph` while a stored contract 8 graph awaits replacement (#869).

- Add the dated region map graph types (`RegionMapGraph`, with its `RegionMapGraphRegion`, `RegionMapGraphParent`, `RegionMapGraphLineageMember`, `RegionMapGraphGenre` and `RegionMapGraphBox` parts) for `schemaVersion: 2` documents, and `LegacyRegionMap` for version 1. The unversioned `RegionMap` accepts only an absent or null `schemaVersion`.
- Add the required `genre_retirement_wave_approvals` array to the `curation_export` response (empty when no rules exist), with the `genre_retirement_wave_approvals` list name. Responses from earlier servers lack it.
- Add the required `iso_3166_qids` array to the `curation_export` response (empty when no rules exist), with the `iso_3166_qids` list name. Responses from earlier servers lack it.
- Add the required `location_aliases` array to the `curation_export` response (empty when no rules exist), with the `location_aliases` list name and the `qid` column kind. Responses from earlier servers do not carry the field.
- Remove `overviewType` and `overviewProvenance` from the genre graph nodes, and set `contractVersion` to 8: an overview is umbrella exactly when it has a member (BehindTheMusicTree/grow-the-music-tree-api#799). Breaking for readers of these fields.
- Add the required `genreHomes` (genre item ID to region IDs) to the region map index.
- Remove `entity_membership_overrides` from the curation list names and from the `curation_export` response.
- Mark `children` and `ascendants` of the detailed genre read-only, which drops them from the writable genre types; they now include graph-only parents and children.
- Publish prereleases from each develop push without waiting for develop CI, which re-ran the tree its pull request had already validated.
- Type integer response fields as numbers within their database column range (`playCount`, `position`, `degree`, `recordingCount`, `firstReleaseYear`, artist `beginYear`/`endYear`) instead of `bigint`, which rejected the numbers JSON parsing yields. A test fails if a generated schema uses `bigint` again.
- Type `essentialSongs` and `catalogue` of the detailed genre instead of untyped records.
- Add `redirect_self_edge` to the `GET curation/review/` reasons, and document the curation history `list` filter as matching a list's former names.

- Split Zod schemas into one module per schema and mark the package side-effect free, so consumers bundle only the schemas they import.

- Publish pending client changes from the next validated develop commit, even when CI was cancelled on the push that introduced them.

- Generate TypeScript types and Zod schemas from grow’s OpenAPI contract.
- Preserve future response enum strings so older clients can display a fallback.

## [0.0.0]

- Establish the release-policy baseline for the package.
