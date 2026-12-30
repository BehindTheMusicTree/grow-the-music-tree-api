# the-music-tree-grow-contracts

Contracts of the documents exchanged with
[`grow-the-music-tree-api`](https://github.com/BehindTheMusicTree/grow-the-music-tree-api), which owns them: it
validates the imports and produces the export. Requires Python 3.12 or newer, jsonschema and pycountry; Django is not required.

```python
from the_music_tree_grow_contracts import SCHEMA_NAMES, first_error, load_schema, validator
from the_music_tree_grow_contracts.curation_lists import CURATION_LISTS, EDGE_COLUMNS
```

| Schema | Document |
| --- | --- |
| `artist` | Artist import row |
| `genealogy` | Music tradition genealogy import |
| `region_map`, `hidden_regions`, `synthesized_overview_alerts` | Files of a region map import |
| `region_map_graph` | Version 2 document of a region map import: the whole dated graph (`schemaVersion: 2`) |
| `places` | Optional `places.json` of a region map import: every identifier accepted as a genre origin, with its current place ID; `places_errors` checks uniqueness and targets |
| `place_reference` | Document of the places of the reference (`places` domain): dated parents, partitions, outline recipes, geometry exemptions and external identifiers (including sorted Wikidata items); `place_reference_errors` checks its envelope and `place_problems` lists every rule a place breaks |
| `curation_resolutions` | Curation resolutions the pipeline reports |
| `curation_export` | `GET /v1/curation/export/` response |
| `region_outlines` | Outlines delivered with a region map import: the region edition they were drawn from, the tileset, and the digest and area of each; `region_outlines_errors` checks it and `drawing_fingerprints` tells whether what draws a place (its recipe or its period outlines) changed since |
| `source_differences` | Differences between the sources and the reference for one object type (`POST /v1/curation/source-differences/`); `source_differences_errors` checks what the schema cannot |
| `changeset` | Export of a reference changeset with its revisions (`GET /v1/reference/changesets/<uuid>/export/`) |
| `reference_edition` | Export of a region or genre edition (`GET /v1/reference/editions/<regions\|genres>/<n>/export/`); `reference_edition_errors` checks its `sha256` |

`region_map` regions are dated. A `country` carries `startYear` and `endYear` (null when open) and, for a head, `members`:
its lineage of states in chronological order, the last one being the head itself. A `country` without `members` is a
former state: it has an `endYear`, no children and no zone, and may be a member of several heads. `admin_unit` and `city`
may carry `startYear`/`endYear`; a `zone` has no dates.

Version 2 (`region_map_graph`) is the dated graph: no reverse lists. Each region has a `kind` (`macro_region`, `country`,
`subdivision`, `cultural_region`, `city` or `district`) and its own `startYear`/`endYear`, and parents itself through `parents`
entries `{id, relation}` without dates: a link holds exactly while both regions exist (`world` always does). `relation`
is `political` (administrative) or `cultural` (area membership), for every kind. Only `macro_region` and
`cultural_region` may take `world` as a parent, always with `cultural`. A `district` has at least one `city` or `district`
among its parents (its other parents are free: a borough older than its city stays under the state until then), and only
a `district` or a `city` may sit under a `city`. `bbox` tells how a place is drawn: a box of zero width and height is a
point drawing, any other box a surface. `region_map_graph_errors(graph)` checks what the schema cannot: these rules, effective
intervals, coverage (every region has an active parent in every selectable year it exists, `minYear` to `maxYear`, both
inclusive), cycles, `buildYear` within the selector bounds, and the lineage: `members` lists each member once, as a region of the graph, in chronological
order, with the dates of those regions, and ends with the region itself; `periodIds` names regions of the graph (metadata,
oldest first by convention; the order is not checked). A message about a region reads `<id>.<field>: ...`. Hidden regions are not part of version 2: a
tradition attaches only to a region of the graph. Shared fixture for the pipelines and the frontend, read from the
repository (not shipped in the wheel): `tests/fixtures/region_map/transfer_1713.graph.json` (a subdivision belongs to
country A until 1713, as the region `C@1600`, and to country V from then, as `C@1713`).

A version 2 graph may carry the historical outlines: `historicalTileset` (sha256) and `historicalAttribution` (the credit
to show with them), given together (the pipeline publishes the tileset as `historical/<sha256>.pmtiles` before
committing the run), and on a region `outlinePeriods`, the years the tileset draws it, as `[start, end)`
pairs. It needs `historicalTileset`; each pair is non-empty, they are chronological without overlap (they may touch), and
they stay within the region's `startYear`/`endYear` (null is unbounded). It is independent of `drawingId`, and of
`periodIds` and `members`.

`curation_export.schema.json` is generated from `curation_lists.py`. After changing a list, regenerate it from the
repository root:

```bash
uv run python -m the_music_tree_grow_contracts.generate
```

`curation_export` always includes `location_aliases` (`alias_qid,canonical_qid,reason`), even when empty.
`curation_export` always includes `song_origins` (`musicbrainz_recording_id,place_id,decision_id,decision_source,reason`)
and `combined_genre_targets` (`item_id,place_id,target_item_id,reason`), even when empty. An empty `place_id` means the
song has no origin; an empty `target_item_id` forces a generated combined genre.
`curation_export` always includes `genre_retirement_wave_approvals` (`fingerprint,reason`): Gold releases a held genre retirement wave only when its fingerprint is listed here, the pattern being `SHA256_PATTERN` (64 lowercase hex). `curation_export` always includes `iso_3166_qids` (`code,decision,wikidata_id,reason`), even when empty; `curation_lists.validate_iso_3166_decision` checks a row's `map`/`unmapped` rule.
Use `curation_lists.validate_location_aliases` on the sequence of QID pairs before indexing it by alias: the
JSON Schema checks individual fields, not uniqueness of alias QIDs or disjointness of aliases and targets.
`curation_export` always includes `identity_languages` (`period_id,language_code,reason`), even when empty. The JSON
Schema checks only the shape of `language_code`: use `curation_lists.validate_identity_languages` to refuse unknown
periods, codes outside the ISO 639-3 inventory of the pinned `pycountry`, and its special codes (`mis`, `mul`, `und`,
`zxx`). Before bumping that pin, check that every
stored code is still in `language_codes()`: a removed code makes the export answer 409.

## Staging prereleases

Each merge into `develop` that touches `src/` or `pyproject.toml` publishes `X.Y.Z.devN` to PyPI (`Grow contracts prerelease` workflow):
`X.Y.Z` is `project.version` and `N` the workflow run number. A `.devN` sorts below the stable `X.Y.Z`, and `pip` ignores it
without `--pre`. Consumers on staging pin it exactly (`the-music-tree-grow-contracts==X.Y.Z.devN`, accepted by uv); `main`
consumers pin a stable release. The PyPI "Provenance" section of each file (PEP 740 attestation) names the commit it was
built from. Once `X.Y.Z` is released (tag `contracts-vX.Y.Z`), a change to the package must bump `project.version`: CI fails
otherwise.

### Region map semantics

Call `first_error("region_map", index)` to check the JSON Schema. If it returns
`None`, call `region_map_index_errors(index)` to check references, dates and
lineages. The semantic validator returns all diagnostic strings in validation
order, or an empty list. It accepts schema-valid indexes and leaves them intact.
For a version 2 graph, use `first_error("region_map_graph", graph)` followed by
`region_map_graph_errors(graph)`.

`parent_coverage_gaps(regions, min_year=..., max_year=...)` is the coverage check of that function as data: it maps each
region id with a gap to its chronological `(start, end)` ranges, `end` excluded. It only reads `id`, `startYear`,
`endYear` and `parents[].id`, so a pipeline can run it before a graph exists.

Both versions require a `sources.geography` block with a notice,
`databaseLicense`, `dataOffer` and dataset credits. Credits must be unique and
sorted by `(license, credit, licenseUrl, sourceUrl, citation)`, with null values
first and strings compared by Unicode code point (case-sensitive, as Python's
`sorted`). `databaseLicense` is `null` unless a credit uses `ODbL-1.0`, in which case
it must identify that license. `dataOffer` may be `null` or give an HTTPS URL
and a version. An index or graph without `sources` is invalid.
