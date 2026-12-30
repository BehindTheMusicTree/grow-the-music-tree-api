# Changelog

## Unreleased

- Breaking: `identifiers` of a `place_reference` place requires `wikidata`, the sorted Wikidata items it refers to (possibly empty). They are references: two places may share one.
- Breaking: a `place_reference` place requires `periodOutlines`, its dated historical outlines (`name`, `fromYear`, `toYear` inclusive, `definition`, `masks`), and a `ne_units` recipe replaces `unions` with `members` (child places) and adds `adminUnits` (Natural Earth `ne_id` of parts that are not places). `place_problems` reports `period_outlines_overlap`.
- Adds the `region_outlines` schema (the outlines delivered with a region map import) with `region_outlines_errors`, and `drawing_fingerprints`, which tells whether what draws a place (its recipe or its period outlines) changed between two editions. Region map regions accept an optional `outline` (`ready`, `pending`, `stale`).
- Documents `retirementReason` on retired values in the `changeset` and `reference_edition` schemas. The schemas still accept older exports without this field.

- Breaking for a strict consumer: `curation_export` requires `song_origins` (`musicbrainz_recording_id, place_id, decision_id, decision_source, reason`, `place_id` may be empty) and `combined_genre_targets` (`item_id, place_id, target_item_id, reason`, `target_item_id` may be empty). Adds `COMBINED_ID_PREFIX`, the reserved id prefix of the combined genres, which is not in `GENERATED_ID_PREFIXES` (overviews only).

- Breaking for a strict consumer: `artist` requires `places`, every known place of the artist, one entry per claim: `relationship` (`birth`, `formation`, `begin`, `base` from MusicBrainz; `birth`, `formation`, `work` from Wikidata), `source` (`musicbrainz` or `wikidata`), `name`, `musicbrainz_area_id`, `kind`, `wikidata_id`, `longitude`, `latitude`, `region_id`. `origin` is unchanged.

- Breaking for a strict consumer: `curation_export` requires `identity_languages` (`period_id, language_code, reason`). `validate_identity_languages` checks period references and ISO 639-3 codes against the pinned `pycountry` inventory, excluding special values.

- Breaking for a strict consumer: `curation_export` carries the new required lists `identity_periods` (`period_id, label, adjective, kind, definition, start_year, end_year, overview_item_id, source, reason`) and `identity_places` (`period_id, place_id, reason`). Adds `validate_identity_registry` and `GENERATED_ID_PREFIXES`.
- `region_map_graph` (version 2) accepts optional `historicalTileset` and `historicalAttribution` (given together) and optional `outlinePeriods` on regions, the `[start, end)` years with a historical outline; `region_map_graph_errors` checks them. A strict consumer that rejects unknown fields must be updated before a graph carries them.
- `place_problems` takes `shape_checked`, the IDs of places whose shape the caller already validated and that it does not check again. The links, cycles and outlines of those places are still checked.
- `place_problems` accepts a `root` place that sits in a `cultural_region` or a `macro_region`: `root` means no administrative parent. `root_with_parent` lists only the parents of another kind (BehindTheMusicTree/grow-the-music-tree-api#808).
- Adds the `place_reference` schema (a `places` document of the reference: labels, kinds, dated parents, partitions, outline recipes and geometry exemptions) with `place_problems`, which lists every rule a place breaks, and `place_reference_errors`, which checks the envelope then the rules. The credit texts are `PLACE_REFERENCE_CREDITS`. The schema cannot bound a string-encoded coordinate, so the rules alone refuse an out-of-range one.
- Adds the `changeset` and `reference_edition` schemas (the exports of the grow reference), with `canonical_bytes`, `digest` and `reference_edition_errors`, which checks an edition's `sha256` against its content.
- Adds the `source_differences` schema (the differences between the sources and the reference for one object type) and `source_differences_errors`, which checks what the schema cannot.
- Breaking for a strict consumer: `curation_export` replaces `admin_unit` with `subdivision` in `entity_additions.entity_kind` and `entity_period_splits.entity_kind`; API migration `0233` renames the existing rows.
- Breaking for a strict consumer: `region_map_graph` (version 2) adds the `district` kind and drops the `point` relation: a `city` takes `political` or `cultural` parents like any other region. A `district` needs a `city` or `district` among its parents, and only districts and cities may sit under a `city`. A `bbox` of zero width and height is a point drawing, any other box a surface.
- Adds `PRUNING_LISTS`: `EXCLUSIVE_LISTS` plus `umbrella_non_stylistic_genres`, the lists whose items the pipeline drops from the genre trees. No schema change.
- Adds the `places` schema (`places.json`, `identifier` and `placeId`) and `places_errors`: the places the pipeline accepts as genre origins, sent optionally with a region map import.
- Breaking for a strict consumer: `curation_export` carries a new required list `genre_origins` (`item_id, place_id, reason`, keyed by `item_id` and `place_id`): the places where a genre was born, replacing its country of origin claims.
- `genre_additions` and `overview_reclassifications` descriptions: regional overview rows are legacy and a reclassified item must be an existing Wikidata item. No schema change.
- `CurationList.column_specs` returns `CurationColumnSpec` dicts, with `choices` on the columns with a closed value set. The `genre_merges` description states the placement rule of the Gold stage.
- `synthesized_overview_alerts` accepts an optional `candidateItemIds`: the Wikidata overviews a generated `LOCAL:region-*` overview can be merged into.
- Breaking: `curation_export` lists `region_parent_overrides` as `child_id, parent_id, action, reason` (`action`: `add` or `remove`), without `start_year`/`end_year`; `child_id` and `parent_id` are entity ids (`QID`, `QID@year` or Glottocode). The `transfer_1713` fixture names the first period `C@1600`.
- Adds `parent_coverage_gaps(regions, *, min_year, max_year)`: every year range in which a region has no active parent, from each region's `id`, `startYear`, `endYear` and `parents[].id` only. `region_map_graph_errors` now names all ranges of a region in one `no parent covers` message instead of the first; accepted and rejected graphs are unchanged.
- Breaking for a strict consumer: `region_map_graph` (version 2) requires a `kind` on every region and `parents` entries without dates (`{id, relation}`: a link holds while both regions exist). `members` is the lineage of a region: each member is a region of the graph, listed at most once, in chronological order, with the dates of those regions, ending with the region itself. `periodIds` names regions of the graph. `world` takes only cultural parents of macro-regions and cultural regions.
- Breaking for a strict consumer: `curation_export` carries a new required gold list `place_anchorings` (`item_id, place_id`, keyed by both): a genre is anchored on a region map node (`QID` or `QID@year`), and Gold resolves the overviews with the-music-tree-geography's `resolve_place_anchors`. `place_id` is an entity id. The `regional_anchorings` list is frozen (replaced by `place_anchorings`).
- Adds `place_graph_parts(index)`: the places, their dated edges, overview ids and listed genres of a version 1 or version 2 region map, read as the-music-tree-geography's `PlaceGraph` expects. Version 1 edges are the map's navigation: `childIds` and `cityIds`. Another `schemaVersion` raises `ValueError`.
- Accepts optional `sources.geography` metadata in both region map formats, with shared validation for credit order, uniqueness, and the ODbL database license. Existing exports remain valid.
- Adds `load_song_umbrella_vectors()` and the versioned `fixtures/song_umbrella_v1.json`: shared cases for song assignments to umbrella genres (assignment before or after the first child, subgenre refinement), consumed by the API and Gold tests. No schema change.
- Adds `load_overview_path_vectors()` and the versioned `fixtures/overview_path_v1.json`: shared cases for the overviews missing above an anchored place of a version 1 map, consumed by the contracts and Gold tests. No schema change.

## 0.8.0

- Adds the version 2 dated graph: `region_map_graph` (`schemaVersion: 2`), with dated `parents` of relation `political`, `cultural` or `point`, no intrinsic `kind` and no reverse lists. `region_map_graph_errors(graph)` validates coverage over the inclusive selector bounds, overlaps, cycles and area chains. Hidden regions are not part of version 2. The version 1 `region_map` and `hidden_regions` schemas are unchanged.
- Breaking for a strict consumer: `curation_export` carries a new required gold list `genre_retirement_wave_approvals` (`fingerprint, reason`, keyed by `fingerprint`): the SHA-256 of a genre retirement wave Gold held above its guard, which Gold releases only when it is approved here.
- Breaking for a strict consumer: `curation_export` carries a new required list `iso_3166_qids` (`code, decision, wikidata_id, reason`, keyed by `code`). `decision` is `map` (`wikidata_id` names the item) or `unmapped` (`wikidata_id` empty); several codes may share one item. `wikidata_id` is a QID of its own in this list, not a tradition id. `validate_iso_3166_decision` checks the decision rule.

## 0.7.0

- Breaking for a strict consumer: `curation_export` requires `location_aliases` (`alias_qid, canonical_qid, reason`). `validate_location_aliases` rejects duplicate aliases, self-aliases, chains and cycles before returning a mapping.

- Breaking for a strict consumer: `curation_export` drops the `place_relation_overrides` list (`child_entity_id, parent_entity_id, extent, reason`); spatial containment is decided in the pipelines' geohistory `place_containment.csv`, not in grow.
- Breaking: `region_map` requires `genreHomes`, an object mapping a genre item ID to the non-empty, duplicate-free list of the regions selecting it selects (a global genre's countries of origin, a regional genre's own anchor places); `region_map_index_errors` checks that each names a region of the index.
- Breaking for a strict consumer: `curation_export` carries two new required geohistory lists, `entity_succession_removals` (`predecessor_entity_id, successor_entity_id, reason`, keyed by both, which must differ) and `historical_periods` (`period_entity_id, region_entity_id, reason`, keyed by `period_entity_id`, which must differ from the region). All four columns are entity ids (Glottocode or QID).
- `region_map` zones accept an optional `periodIds`; `region_map_index_errors` checks that each names a known former state (a `country` without `members`) listed under a single zone.
- Breaking: `RETIRED_HISTORY_LISTS` is removed: grow's curation history no longer filters by a retired list name, and pipelines clean their Bronze generically.
- `entity_time_span_overrides` gains the boolean column `is_open_ended` (before `reason`): true removes the sourced end of the entity and excludes an `end_year`.
- Breaking for a strict consumer: `curation_export` carries a new required geohistory list `entity_period_splits` (`wikidata_id, start_year, end_year, entity_kind, reason`, keyed by `wikidata_id` and `start_year`): one Wikidata item stands for dated entities `<QID>@<start_year>`. `ENTITY_ID_PATTERN` accepts those period ids.
- Breaking for a strict consumer: `entity_time_span_overrides` gains the boolean column `is_open_start` (after `is_open_ended`): true removes the sourced start of the entity and excludes a `start_year`.

## 0.6.0

- Expose `region_map_index_errors` so exporters and Grow can apply the same semantic checks to schema-valid region map indexes.

## 0.5.0

- `entity_additions.entity_kind` accepts `country`: a former state (civilization, colony) drawn from a historical source, dated by its time span. `historical_country` is removed from the choices (breaking): a former state is a dated `country`; migration `0182` of the API renamed existing rows.

## 0.4.0

- Breaking: `global_parent_additions`, `regional_overview_additions` and `local_identities` are replaced by one list, `genre_additions` (`item_id`, `is_overview`, `label`, `decision_id`, `decision_source`, `reason`). `item_id` is a `LOCAL:` id or, for an overview, a QID. The three old names join `RETIRED_HISTORY_LISTS`; `genre_additions` is a graph list and the only member of `ADDITION_LISTS`. `is_overview` is a boolean column, and the `kind` column (with `expression`) is gone.

## 0.3.0

- Breaking for a strict consumer: `curation_export` carries a new required geohistory list `entity_lineage_overrides` (`member_entity_id, head_entity_id, action, reason`, keyed by `(member_entity_id, head_entity_id)`, `action` is `add` or `remove`). `member_entity_id` and `head_entity_id` are entity ids (Glottocode or QID).
- Breaking: `region_map` regions are a union discriminated by `kind` (`country`, `admin_unit`, `city`, `zone`). A `country` requires `startYear` and `endYear` (integer or null) and may carry `members`, its lineage (`id`, `name`, `startYear`, `endYear`, all required, at least one). `admin_unit` and `city` accept optional `startYear` (integer) and `endYear`; `zone` has no dates.
- A `country` with `members` is a head (the present-day country, last member is itself); a `country` without `members` is a former state (non-null `endYear`, no children), which several heads may list.

## 0.2.0

- Breaking: `curation_export` no longer carries `genre_alias_version` (the export is always the id-based genre alias contract) nor the deprecated `overview_status_overrides`; `target_item_id` is a required, non-empty `genre_alias` column; `LEGACY_GENRE_ALIAS_COLUMNS` is removed and `is_optional_column` takes the column only.
- Breaking: genre edge rows of `curation_export` are `decision_id, item_id, relation, target_item_id, action, reason`; `relation` is `classification`, `derivation` or `influence`, `action` is `assert` or `prohibit` (required). `parent_item_id` and `exclude_other_parents` are gone. `EDGE_RELATIONS` and `EDGE_ACTIONS` are exported.
- Breaking: lists renamed `canonical_roots` → `global_roots` (`CANONICAL_ROOTS_LIST` → `GLOBAL_ROOTS_LIST`), `canonical_parent_additions` → `global_parent_additions`, `canonical_genre_scene` → `global_genre_scene`, `canonical_genre_pop_side` → `global_genre_pop_side`, `forced_canonical_genres` → `forced_global_genres`.
- Breaking: `regional_memberships` and `genre_derivations` are folded into the genre edges; `EDGE_PROJECTION_LISTS` is removed (its names join `RETIRED_HISTORY_LISTS`).
- Breaking: `curation_resolutions` no longer accepts the `exclusive_parent_regional` review reason.
- Breaking: `region_map` genre `relation` `canonical` is renamed `global`.

## 0.1.1

- Release only: 0.1.0 was tagged by no run (the release policy was new on `main`), so this is the first version published to PyPI. No contract change.

## 0.1.0

- First published version: the Gold contract schemas owned by grow (`artist`, `genealogy`, `region_map`, `hidden_regions`, `synthesized_overview_alerts`, `curation_resolutions`, `curation_export`), `load_schema(name)` and the curation list columns.

## 0.0.0

- Unpublished baseline of the release policy; the first published version is a later bump.
