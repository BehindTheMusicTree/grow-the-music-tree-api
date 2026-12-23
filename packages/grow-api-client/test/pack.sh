#!/usr/bin/env bash
set -euo pipefail

destination=$1
mkdir -p "$destination/consumer"
tarball=$(npm pack --pack-destination "$destination" --silent)
npm install --prefix "$destination/consumer" --no-audit --no-fund "$destination/$tarball"
cat > "$destination/consumer/contract.mts" <<'TS'
import {
  type CriteriaAscendant,
  type V1PipelineImportsUnresolvedGenreTagsCreateResponse,
  type V1GenealogyRetrieveResponse,
  type V1GenresHistoryListResponse,
  zCriteriaAscendant,
  zV1GenealogyRetrieveResponse,
  zV1GenresHistoryListResponse,
} from "@behindthemusictree/grow-api";
import rootContract from "@behindthemusictree/grow-api/root-contract.json" with { type: "json" };

const lineage: CriteriaAscendant = zCriteriaAscendant.parse({
  ascendant: { uuid: "1df64597-541c-41d8-9d0b-a8c7c25e9a29", name: "Rock music" },
  degree: 1,
});
if (lineage.degree !== 1) throw new Error("Criteria ascendant export failed");
const skipped: V1PipelineImportsUnresolvedGenreTagsCreateResponse = undefined;
// @ts-expect-error Nonempty alias report responses must be import runs.
const invalidReport: V1PipelineImportsUnresolvedGenreTagsCreateResponse = 42;
const history: V1GenresHistoryListResponse = zV1GenresHistoryListResponse.parse([]);
const genealogy: V1GenealogyRetrieveResponse = { columns: [], regions: [], bands: [], successions: [], traditions: [], traditionLinks: [] };
const regionLabel: string | undefined = genealogy.regions[0]?.label;
// @ts-expect-error A genealogy response requires arrays for its regions.
const invalid: V1GenealogyRetrieveResponse = { ...genealogy, regions: 1 };
if (history.length !== 0 || typeof zV1GenealogyRetrieveResponse.parse !== "function") throw new Error("Package exports failed");
if (rootContract.schemaVersion !== 1 || !rootContract.roots.some((root) => root.role === "world")) {
  throw new Error("Root contract export failed");
}
TS
# Use the package's compiler against the installed package and its declarations.
pnpm exec tsc --ignoreConfig --strict --module NodeNext --noEmit "$destination/consumer/contract.mts"
node "$destination/consumer/contract.mts"
# Importing one schema must not pull the others into a consumer bundle. esbuild comes from the
# package's devDependencies and resolves the installed tarball from the consumer directory.
node --input-type=module - "$(cd "$destination/consumer" && pwd)" <<'JS'
import { build } from "esbuild";

async function bundleSize(contents) {
  const { outputFiles } = await build({
    stdin: { contents, resolveDir: process.argv[2] },
    bundle: true,
    format: "esm",
    minify: true,
    external: ["zod"],
    write: false,
  });
  return outputFiles[0].contents.byteLength;
}

const single = await bundleSize('export { zV1GenresHistoryListResponse } from "@behindthemusictree/grow-api";');
const whole = await bundleSize('import * as api from "@behindthemusictree/grow-api"; globalThis.api = api;');
console.log(`Bundle sizes in bytes: one schema ${single}, whole package ${whole}`);
if (single >= 2_000) throw new Error(`One schema bundles ${single} bytes; unused schemas are not dropped`);
if (whole <= 100_000) throw new Error(`The whole package bundles only ${whole} bytes; the size check is not measuring it`);
JS
