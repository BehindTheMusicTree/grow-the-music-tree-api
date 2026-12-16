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
| `curation_resolutions` | Curation resolutions the pipeline reports |
| `curation_export` | `GET /v1/curation/export/` response |

`region_map` regions are dated. A `country` carries `startYear` and `endYear` (null when open) and, for a head, `members`:
its lineage of states in chronological order, the last one being the head itself. A `country` without `members` is a
former state: it has an `endYear`, no children and no zone, and may be a member of several heads. `admin_unit` and `city`
may carry `startYear`/`endYear`; a `zone` has no dates.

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
