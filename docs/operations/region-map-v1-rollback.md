# Rolling back the region map to version 1

Since grow-the-music-tree-api#769, the API reads and imports only the dated region map graph (`schemaVersion: 2`). The version 1 reader, the `hidden_regions.json` file and the `hiddenRegions`, `kind` and `hidden` fields are removed. An index without `schemaVersion: 2` is refused, and a run must carry exactly `index.json` and `synthesized_overview_alerts.json`.

Migration `0207` reverses only when the latest index is version 1. Once version 2 is stored, its reverse refuses and names this page.

## What can be restored

| Environment | Version 1 copy | Source |
| --- | --- | --- |
| staging | `index.json`, `index.json.gz`, `hidden_regions.json`, with `SHA256SUMS` and `MANIFEST.md` | `~/.local/share/agent-config/repos/40a1f714e019/backups/region-map-v1-staging-snapshot31/` (snapshot 31, import run 458) |
| production | none: no copy was taken before the v2 import | revert of the removal PR only |

The staging backup has no version 1 alerts file: the snapshot table does not store it. A staging restore must take the alerts from another source or accept their loss.

## Procedure

1. Stop publishing version 2: confirm no import run is active (`scripts/vps-read.sh run-status --env <env>`), then wait for imports to drain.
2. Revert the removal PR, or deploy a release that still reads version 1. This is the only way the API accepts a version 1 import again. Pipelines must export version 1 for that release.
3. Re-import the version 1 bundle through the import endpoints (`index.json`, `hidden_regions.json`, alerts). Check that `GET /v1/regions/map/` answers 200 and that a repeated request with `If-None-Match` answers 304.
4. To run the binaries before `0207` and `0208`, reverse `0208` first: its reverse refuses while `region_parent_overrides` rows exist, so export and clear them before (keep the export). Then reverse `0207` once the version 1 index is stored: its reverse refills `hidden_regions_checksum` from the stored files.

Restoring the files from the backup alone does not serve version 1: the reader is removed from the code. The backup is useful only with step 2.
