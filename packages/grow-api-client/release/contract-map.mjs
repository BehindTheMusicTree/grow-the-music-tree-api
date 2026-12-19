import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { readGraphContractVersion } from "./graph-contract.mjs";
import { planPath, readReleasePlan, stablePattern } from "./plan.mjs";

const tagPrefix = "api-client-v";
const root = fileURLToPath(new URL("../../../", import.meta.url));

function git(directory, ...args) {
  return execFileSync("git", ["-C", directory, ...args], { encoding: "utf8" }).trim();
}

function parseStable(version) {
  const match = stablePattern.exec(version);
  if (!match) throw new Error(`Unexpected stable version: ${version}`);
  return match.slice(1).map(Number);
}

function compare(left, right) {
  for (const [index, value] of left.entries()) {
    if (value !== right[index]) return Math.sign(value - right[index]);
  }
  return 0;
}

// Lists the develop commits a stable release brings in, so a consumer can tell which
// contract changes a given API version carries (read by the frontend contract check, #807).
export function buildContractMap({ directory = root, tag, plan, graphContractVersion }) {
  if (!tag.startsWith(tagPrefix)) throw new Error(`Unexpected stable tag: ${tag}`);
  const version = tag.slice(tagPrefix.length);
  if (version !== plan.apiVersion) {
    throw new Error(`Stable tag ${tag} does not match the planned API version ${plan.apiVersion}`);
  }

  const current = parseStable(version);
  const previous = git(directory, "tag", "--list", `${tagPrefix}*`)
    .split("\n")
    .filter((name) => name && name !== tag && stablePattern.test(name.slice(tagPrefix.length)))
    .map((name) => ({ name, parts: parseStable(name.slice(tagPrefix.length)) }))
    .filter(({ parts }) => compare(parts, current) < 0)
    .sort((left, right) => compare(right.parts, left.parts))[0];

  // Without an earlier stable, the map starts where the release plan was introduced.
  const base = previous
    ? git(directory, "rev-list", "-n1", previous.name)
    : git(directory, "log", "--diff-filter=A", "--format=%H", "-n1", tag, "--", planPath);
  if (!base) throw new Error(`No base commit for ${tag}: no earlier stable and no commit introduced ${planPath}`);

  const sources = git(directory, "rev-list", "--reverse", `${base}..${tag}`).split("\n").filter(Boolean);
  return {
    apiVersion: plan.apiVersion,
    graphContractVersion,
    plannedFrom: git(directory, "rev-parse", `${tag}:${planPath}`),
    baseTag: previous?.name ?? null,
    base,
    sources,
  };
}

if (import.meta.main) {
  const tag = process.argv[2];
  if (!tag) throw new Error("Usage: contract-map.mjs api-client-vX.Y.Z");
  const map = buildContractMap({ tag, plan: readReleasePlan(), graphContractVersion: readGraphContractVersion() });
  process.stdout.write(`${JSON.stringify(map, null, 2)}\n`);
}
