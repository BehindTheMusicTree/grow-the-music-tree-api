# the-music-tree-grow-contracts

Contracts of the documents exchanged with
[`grow-the-music-tree-api`](https://github.com/BehindTheMusicTree/grow-the-music-tree-api), which owns them: it
validates the imports and produces the export. Requires Python 3.12 or newer and jsonschema; Django is not required.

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
| `curation_resolutions` | Curation resolutions the pipeline reports |
| `curation_export` | `GET /v1/curation/export/` response |

`region_map` regions are dated. A `country` carries `startYear` and `endYear` (null when open) and, for a head, `members`:
its lineage of states in chronological order, the last one being the head itself. A `country` without `members` is a
former state: it has an `endYear`, no children and no zone, and may be a member of several heads. `admin_unit` and `city`
may carry `startYear`/`endYear`; a `zone` has no dates.

Version 2 (`region_map_graph`) is the dated graph: no `kind`, no reverse lists. Each region
parents itself through dated `parents` entries `{id, relation, startYear, endYear}`, where `relation` is `political`
(administrative; `political` to `world` is independence), `cultural` (area membership; a top-level area links to
`world`) or `point` (city attachment). `region_map_graph_errors(graph)` checks what the schema cannot: effective
intervals, coverage of every selectable year (`minYear` to `maxYear`, both inclusive), overlaps, cycles and area chains.
Hidden regions are not part of version 2: a tradition attaches only to a region of the graph. Several political parents may hold at the same time (a transfer, a shared administration): only overlaps of the same parent edge, political versus point, and world versus non-world are errors. Shared fixtures for the pipelines and the frontend, read from the repository (not shipped in the wheel): `tests/fixtures/region_map/transfer_1713.*.json`
(X is A in 1712 and B in 1713).

`curation_export.schema.json` is generated from `curation_lists.py`. After changing a list, regenerate it from the
repository root:

```bash
uv run python -m the_music_tree_grow_contracts.generate
```

`curation_export` always includes `location_aliases` (`alias_qid,canonical_qid,reason`), even when empty.
`curation_export` always includes `genre_retirement_wave_approvals` (`fingerprint,reason`): Gold releases a held genre retirement wave only when its fingerprint is listed here, the pattern being `SHA256_PATTERN` (64 lowercase hex). `curation_export` always includes `iso_3166_qids` (`code,decision,wikidata_id,reason`), even when empty; `curation_lists.validate_iso_3166_decision` checks a row's `map`/`unmapped` rule.
Use `curation_lists.validate_location_aliases` on the sequence of QID pairs before indexing it by alias: the
JSON Schema checks individual fields, not uniqueness of alias QIDs or disjointness of aliases and targets.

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

Both versions accept an optional `sources.geography` block with a notice,
`databaseLicense`, `dataOffer` and dataset credits. Credits must be unique and
sorted by `(license, credit, licenseUrl, sourceUrl, citation)`, with null values
first and strings compared by Unicode code point (case-sensitive, as Python's
`sorted`). `databaseLicense` is `null` unless a credit uses `ODbL-1.0`, in which case
it must identify that license. `dataOffer` may be `null` or give an HTTPS URL
and a version. Existing indexes without `sources` remain valid.
