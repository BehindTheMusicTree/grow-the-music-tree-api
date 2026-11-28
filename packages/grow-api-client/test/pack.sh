#!/usr/bin/env bash
set -euo pipefail

destination=$1
mkdir -p "$destination/consumer"
tarball=$(npm pack --pack-destination "$destination" --silent)
npm install --prefix "$destination/consumer" --no-audit --no-fund "$destination/$tarball"
cat > "$destination/consumer/contract.mts" <<'TS'
import {
  type V1GenealogyRetrieveResponse,
  type V1GenresHistoryListResponse,
  zV1GenealogyRetrieveResponse,
  zV1GenresHistoryListResponse,
} from "@behindthemusictree/grow-api";

const history: V1GenresHistoryListResponse = zV1GenresHistoryListResponse.parse([]);
const genealogy: V1GenealogyRetrieveResponse = { columns: [], regions: [], bands: [], successions: [], traditions: [], traditionLinks: [] };
const regionLabel: string | undefined = genealogy.regions[0]?.label;
// @ts-expect-error A genealogy response requires arrays for its regions.
const invalid: V1GenealogyRetrieveResponse = { ...genealogy, regions: 1 };
if (history.length !== 0 || typeof zV1GenealogyRetrieveResponse.parse !== "function") throw new Error("Package exports failed");
TS
# Use the package's compiler against the installed package and its declarations.
pnpm exec tsc --ignoreConfig --strict --module NodeNext --noEmit "$destination/consumer/contract.mts"
node "$destination/consumer/contract.mts"
