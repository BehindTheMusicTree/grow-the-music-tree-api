import { execFileSync, spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { readReleasePlan, stablePattern } from "./plan.mjs";

const packageName = "@behindthemusictree/grow-api";
const registry = "https://registry.npmjs.org";
const packageUrl = `${registry}/@behindthemusictree%2fgrow-api`;
const nextPattern = new RegExp(stablePattern.source.slice(0, -1) + "-next\\.(0|[1-9]\\d*)$");
const shaPattern = /^[a-f0-9]{40}$/;
const root = fileURLToPath(new URL("../../../", import.meta.url));
const inputs = ["packages/grow-api-client/", "openapi.yaml", "LICENSE"];
// The bootstrap manifest predates growApiSource. npm audit signatures verified this source and digest.
const historicalNext = {
  version: "0.1.0-next.1",
  sourceSha: "deaea94de2c4518a18ee3b29294ca513e6f2dd83",
  integrity: "sha512-mwZuNd+ULDzOXrIEHLW8VJovqRh4s3a467AGdKgXy319nQgQVESOa06B3wc5WSLLx4bhIC5jUy3KODfWsd5zbw==",
};

function parse(version, pattern) {
  const match = pattern.exec(version);
  if (!match || match[0] !== version) throw new Error(`Unexpected version: ${JSON.stringify(version)}`);
  const components = match.slice(1).map(Number);
  if (!components.every(Number.isSafeInteger)) throw new Error(`Version exceeds npm SemVer range: ${version}`);
  return components;
}

function compare(left, right) {
  for (const [index, value] of left.entries()) {
    if (value !== right[index]) return Math.sign(value - right[index]);
  }
  return 0;
}

export function validateDispatch({ GITHUB_REF, GITHUB_SHA, VERSION, PUBLISH, EXPECTED_SHA, EXPECTED_INTEGRITY }, plan) {
  if (GITHUB_REF !== "refs/heads/develop") throw new Error(`Unexpected workflow ref: ${GITHUB_REF}`);
  if (PUBLISH === "true" || EXPECTED_SHA) {
    if (!/^[a-f0-9]{40}$/.test(EXPECTED_SHA) || EXPECTED_SHA !== GITHUB_SHA) {
      throw new Error(`Expected source SHA ${EXPECTED_SHA || "(missing)"} differs from event SHA ${GITHUB_SHA}`);
    }
  }
  if (PUBLISH === "true" || EXPECTED_INTEGRITY) {
    if (!/^sha512-[A-Za-z0-9+/]{86}==$/.test(EXPECTED_INTEGRITY)) {
      throw new Error("Expected a SHA-512 integrity value in sha512-<base64> format");
    }
  }
  const requested = parse(VERSION, nextPattern);
  if (compare(requested.slice(0, 3), parse(plan.apiVersion, stablePattern)) !== 0) {
    throw new Error(`Prerelease ${VERSION} must target the planned API version ${plan.apiVersion}`);
  }
}

export function assertAboveStable(apiVersion, metadata) {
  const stables = Object.keys(metadata?.versions ?? {})
    .filter((version) => stablePattern.test(version))
    .map((version) => parse(version, stablePattern));
  if (!stables.length) return;
  const latest = stables.reduce((max, version) => (compare(version, max) > 0 ? version : max));
  if (compare(parse(apiVersion, stablePattern), latest) <= 0) {
    throw new Error(`Planned API version ${apiVersion} must be above the published stable ${latest.join(".")}`);
  }
}

// A prerelease must never move the stable line: `latest` is reserved for stable releases.
export function assertLatestUnchanged(before, after) {
  if (before?.latest !== after?.latest) {
    throw new Error(`The latest tag moved from ${before?.latest ?? "(missing)"} to ${after?.latest ?? "(missing)"} during a prerelease publication`);
  }
}

function checkRegistryState({ version, integrity, metadata, tags }) {
  if (metadata !== null && metadata.dist?.integrity !== integrity) {
    throw new Error(`Registry integrity for ${version} is ${metadata.dist?.integrity}, expected ${integrity}`);
  }
  if (tags?.latest === version) throw new Error(`The latest tag already points to prerelease ${version}`);
  const requested = parse(version, nextPattern);
  return tags?.next === undefined ? -1 : compare(parse(tags.next, nextPattern), requested);
}

export function publicationDecision({ version, integrity, metadata, tags }) {
  const order = checkRegistryState({ version, integrity, metadata, tags });
  if (metadata === null) {
    if (order >= 0) throw new Error(`Cannot publish missing version ${version} with next at ${tags.next}`);
    return "publish";
  }

  if (order < 0) throw new Error(`Existing version ${version} has next at ${tags?.next ?? "(missing)"}`);
  return "verify";
}

export function selectVersion(metadata, plan) {
  const core = parse(plan.apiVersion, stablePattern);
  const last = Object.keys(metadata.versions)
    .filter((version) => nextPattern.test(version))
    .map((version) => parse(version, nextPattern))
    .reduce((suffix, version) => compare(version.slice(0, 3), core) === 0 ? Math.max(suffix, version[3]) : suffix, -1);
  const version = `${plan.apiVersion}-next.${last + 1}`;
  parse(version, nextPattern);
  return version;
}

// A new planned API version retargets next. A graph contract change needs no check here:
// it changes openapi.yaml, one of the package inputs.
function sameTarget(next, plan) {
  return next.entry.growApi?.apiVersion === plan.apiVersion;
}

export function stampManifest(manifest, { version, sourceSha, plan, graphContractVersion }) {
  const core = parse(version, nextPattern).slice(0, 3).join(".");
  if (core !== plan.apiVersion) {
    throw new Error(`Prerelease ${version} does not match the planned API version ${plan.apiVersion}`);
  }
  return {
    ...manifest,
    version,
    growApiSource: sourceSha,
    growApi: { apiVersion: plan.apiVersion, graphContractVersion, provisional: true },
  };
}

function currentNext(metadata) {
  const version = metadata?.["dist-tags"]?.next;
  if (!version) return undefined;
  const entry = metadata.versions?.[version];
  if (!entry) throw new Error(`npm metadata is missing the current next version ${version}`);
  return { version, entry };
}

export function nextSource(next) {
  if (!next) throw new Error("Publish the bootstrap prerelease before enabling automatic publication");
  const { version, entry } = next;
  if (shaPattern.test(entry.growApiSource)) return entry.growApiSource;
  if (version === historicalNext.version && entry.growApiSource === undefined &&
      entry.dist?.integrity === historicalNext.integrity) {
    return historicalNext.sourceSha;
  }
  throw new Error(`npm next version ${version} has no usable source SHA`);
}

function gitStatus(directory, args, allowed) {
  const result = spawnSync("git", args, { cwd: directory, encoding: "utf8" });
  if (result.error) throw result.error;
  if (!allowed.includes(result.status)) {
    throw new Error(`git ${args.join(" ")} failed (${result.status ?? result.signal}): ${result.stderr.trim()}`);
  }
  return result.status;
}

function sourceOrder(sourceSha, next, directory) {
  const current = nextSource(next);
  for (const sha of new Set([current, sourceSha])) {
    if (!shaPattern.test(sha)) throw new Error(`Invalid source SHA: ${sha}`);
    gitStatus(directory, ["cat-file", "-e", `${sha}^{commit}`], [0]);
  }
  if (sourceSha === current) return 0;
  if (gitStatus(directory, ["merge-base", "--is-ancestor", current, sourceSha], [0, 1]) === 0) return 1;
  if (gitStatus(directory, ["merge-base", "--is-ancestor", sourceSha, current], [0, 1]) === 0) return -1;
  throw new Error(`Source ${sourceSha} and npm next source ${current} have divergent histories`);
}

export function requirePublishableSource(sourceSha, next, directory = root) {
  if (sourceOrder(sourceSha, next, directory) < 0) {
    throw new Error(`Source ${sourceSha} is older than the published npm next source`);
  }
}

export function decideBuild(metadata, plan, sourceSha, { directory = root, retry = false } = {}) {
  const next = currentNext(metadata);
  const order = sourceOrder(sourceSha, next, directory);
  if (retry) {
    const existing = Object.entries(metadata.versions)
      .filter(([version, entry]) => nextPattern.test(version) && entry.growApiSource === sourceSha)
      .sort(([left], [right]) => compare(parse(right, nextPattern), parse(left, nextPattern)));
    if (existing.length) return { action: "verify", version: existing[0][0] };
  }
  if (order < 0) return { action: "skip", reason: "A newer develop commit is already on npm next" };
  if (sameTarget(next, plan) && (order === 0 || gitStatus(directory, [
    "diff", "--no-ext-diff", "--quiet", nextSource(next), sourceSha, "--", ...inputs,
  ], [0, 1]) === 0)) {
    return { action: "skip", reason: "Package inputs match npm next" };
  }
  // A stale plan after a stable release is refused only when a publication would follow.
  assertAboveStable(plan.apiVersion, metadata);
  return { action: "publish", version: selectVersion(metadata, plan) };
}

async function readRegistry(url, request = fetch) {
  const response = await request(url, {
    headers: { "Cache-Control": "no-cache" },
    signal: AbortSignal.timeout(30_000),
  });
  if (response.status === 404) return null;
  if (response.status !== 200) throw new Error(`npm registry returned HTTP ${response.status} for ${url}`);
  const data = await response.json();
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new Error(`Invalid npm registry response for ${url}`);
  }
  return data;
}

export async function readPublication(version, request) {
  const [metadata, packageMetadata] = await Promise.all([
    readRegistry(`${packageUrl}/${version}`, request),
    readRegistry(packageUrl, request),
  ]);
  const tags = packageMetadata?.["dist-tags"];
  if (packageMetadata && (!tags || typeof tags !== "object" || Array.isArray(tags))) {
    throw new Error("npm package metadata is missing its dist-tags object");
  }
  return { metadata, tags, next: currentNext(packageMetadata) };
}

function npm(...args) {
  return execFileSync("npm", [...args, `--registry=${registry}`], {
    encoding: "utf8",
    stdio: ["ignore", args.includes("--json") ? "pipe" : "inherit", "inherit"],
  });
}

function npmAfterPropagation(...args) {
  try {
    return npm(...args, "--json", "--prefer-online");
  } catch (error) {
    let code;
    try {
      code = JSON.parse(error.stdout).error?.code;
    } catch {
      throw error;
    }
    if (code !== "E404" && code !== "ETARGET") throw error;
    process.stderr.write(`npm ${args[0]} returned ${code} while waiting for registry propagation\n`);
  }
}

export async function waitForPublication(
  version,
  integrity,
  { request, verify = () => true, pause = () => delay(10_000), attempts = 12 } = {},
) {
  let next;
  for (let attempt = 0; attempt < attempts; attempt++) {
    if (attempt > 0) await pause();
    const state = await readPublication(version, request);
    next = state.tags?.next;
    if (checkRegistryState({ version, integrity, ...state }) >= 0 &&
        state.metadata?.dist?.attestations?.url && await verify()) {
      return { metadata: state.metadata, tags: state.tags };
    }
  }
  throw new Error(`Could not verify registry integrity, next tag and provenance for ${version}; next=${next ?? "(missing)"}`);
}

export function checkVerifiedProvenance(audit, { version, integrity, sourceSha }) {
  const sha512 = Buffer.from(integrity.slice("sha512-".length), "base64").toString("hex");
  const sourceUri = "git+https://github.com/BehindTheMusicTree/grow-the-music-tree-api@refs/heads/develop";
  const verified = audit.verified?.some(({ name, version: auditedVersion, attestationBundles }) =>
    name === packageName && auditedVersion === version &&
    attestationBundles?.some(({ bundle }) => {
      const payload = bundle?.dsseEnvelope?.payload;
      if (!payload) return false;
      // The signed statement binds the provenance type and digest to the artifact.
      const statement = JSON.parse(Buffer.from(payload, "base64").toString("utf8"));
      const build = statement.predicate?.buildDefinition;
      return statement.predicateType === "https://slsa.dev/provenance/v1" &&
        statement.subject?.[0]?.digest?.sha512 === sha512 &&
        build?.externalParameters?.workflow?.path === ".github/workflows/api-client-next.yml" &&
        build.resolvedDependencies?.some(({ uri, digest }) => uri === sourceUri && digest?.gitCommit === sourceSha);
    }),
  );
  if (!verified) {
    throw new Error(`npm audit did not verify SLSA provenance for ${packageName}@${version} (${integrity}) from ${sourceSha}`);
  }
}

async function publish(tarball, version, integrity) {
  const current = await readPublication(version);
  if (publicationDecision({ version, integrity, ...current }) === "publish") {
    assertAboveStable(version.split("-")[0], await readRegistry(packageUrl));
    requirePublishableSource(process.env.GITHUB_SHA, current.next);
    npm("publish", tarball, "--access", "public", "--tag", "next", "--provenance");
  }

  const consumer = mkdtempSync(join(process.env.RUNNER_TEMP, "grow-api-next-install-"));
  try {
    const { metadata, tags } = await waitForPublication(version, integrity, {
      verify: () => verifyRegistryInstall(consumer, { version, integrity, sourceSha: process.env.GITHUB_SHA }),
    });
    assertLatestUnchanged(current.tags, tags);
    process.stdout.write(`Verified ${packageName}@${version} (${integrity}), next=${tags.next}, provenance=${metadata.dist.attestations.url}\n`);
  } finally {
    rmSync(consumer, { recursive: true, force: true });
  }
}

function verifyRegistryInstall(consumer, expected) {
  const { version, integrity } = expected;
  const install = npmAfterPropagation("install", "--prefix", consumer, "--save-exact", "--ignore-scripts", "--no-audit", "--no-fund", `${packageName}@${version}`);
  if (install === undefined) return false;
  const lockfile = JSON.parse(readFileSync(join(consumer, "package-lock.json"), "utf8"));
  const installed = lockfile.packages?.[`node_modules/${packageName}`];
  if (installed?.version !== version || installed?.integrity !== integrity) {
    throw new Error(`Installed version/integrity was ${installed?.version}/${installed?.integrity}, expected ${version}/${integrity}`);
  }
  const audit = npmAfterPropagation("audit", "signatures", "--prefix", consumer, "--include-attestations");
  if (audit === undefined) return false;
  checkVerifiedProvenance(JSON.parse(audit), expected);
  return true;
}

if (import.meta.main) {
  const [command, argument] = process.argv.slice(2);
  const manifestPath = new URL("../package.json", import.meta.url);
  if (command === "version") {
    const metadata = await readRegistry(packageUrl);
    const decision = decideBuild(metadata, readReleasePlan(), process.env.GITHUB_SHA, {
      retry: Number(process.env.GITHUB_RUN_ATTEMPT) > 1,
    });
    if (decision.action === "skip") process.stderr.write(`${decision.reason}\n`);
    else process.stdout.write(`${decision.version}\n`);
  } else if (command === "prepare") {
    validateDispatch(process.env, readReleasePlan());
  } else if (command === "stamp" && argument) {
    const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
    // Imported here: the other commands run before the package dependencies are installed.
    const { readGraphContractVersion } = await import("./graph-contract.mjs");
    const stamped = stampManifest(manifest, {
      version: argument,
      sourceSha: process.env.GITHUB_SHA,
      plan: readReleasePlan(),
      graphContractVersion: readGraphContractVersion(),
    });
    writeFileSync(manifestPath, `${JSON.stringify(stamped, null, 2)}\n`);
  } else if (command === "publish" && argument) {
    await publish(argument, process.env.VERSION, process.env.EXPECTED_INTEGRITY);
  } else {
    throw new Error("Usage: next.mjs version | prepare | stamp <version> | publish <tarball>");
  }
}
