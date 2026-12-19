import { readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { parse } from "yaml";

const root = fileURLToPath(new URL("../../../", import.meta.url));
const schema = "GenreGraph";

// The genre graph contract is a fact of the served schema, not a release decision:
// read it from openapi.yaml so the published metadata cannot drift from the API.
export function graphContractVersion(spec) {
  const values = spec?.components?.schemas?.[schema]?.properties?.contractVersion?.enum;
  if (!Array.isArray(values) || values.length !== 1 || !Number.isSafeInteger(values[0]) || values[0] < 1) {
    throw new Error(
      `openapi.yaml must pin ${schema}.contractVersion to one positive integer, got ${JSON.stringify(values)}`,
    );
  }
  return values[0];
}

export function readGraphContractVersion(directory = root) {
  return graphContractVersion(parse(readFileSync(join(directory, "openapi.yaml"), "utf8")));
}
