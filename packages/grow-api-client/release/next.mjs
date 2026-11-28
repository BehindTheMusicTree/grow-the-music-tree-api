import { execFileSync, spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const packageName = "@behindthemusictree/grow-api";
const registry = "https://registry.npmjs.org";
const packageUrl = `${registry}/@behindthemusictree%2fgrow-api`;
const stablePattern = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/;
const nextPattern = new RegExp(stablePattern.source.slice(0, -1) + "-next\\.(0|[1-9]\\d*)$");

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

export function validateDispatch({ GITHUB_REF, GITHUB_SHA, VERSION, PUBLISH, EXPECTED_SHA, EXPECTED_INTEGRITY }, stable) {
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
  if (compare(requested.slice(0, 3), parse(stable, stablePattern)) <= 0) {
    throw new Error(`Prerelease ${VERSION} must target a version above stable ${stable}`);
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

export function selectVersion(metadata, stable, sourceSha, isAncestor = () => false) {
  const tracked = parse(stable, stablePattern);
  const next = metadata?.["dist-tags"]?.next;
  if (!next) throw new Error("Publish the bootstrap prerelease before enabling automatic publication");

  const current = parse(next, nextPattern);
  const currentRelease = metadata.versions?.[next];
  if (!currentRelease) throw new Error(`npm metadata is missing the current next version ${next}`);
  const versions = Object.entries(metadata.versions);
  const existing = versions.find(([version, entry]) => nextPattern.test(version) && entry.growApiSource === sourceSha);
  if (existing) return existing[0];

  const currentSource = currentRelease.growApiSource;
  if (/^[a-f0-9]{40}$/.test(currentSource) && isAncestor(sourceSha, currentSource)) return null;

  const core = compare(current.slice(0, 3), tracked) > 0
    ? current.slice(0, 3)
    : [tracked[0], tracked[1] + 1, 0];
  const last = versions
    .filter(([version]) => nextPattern.test(version))
    .map(([version]) => parse(version, nextPattern))
    .reduce((suffix, version) => compare(version.slice(0, 3), core) === 0 ? Math.max(suffix, version[3]) : suffix, -1);
  const version = `${core.join(".")}-next.${last + 1}`;
  parse(version, nextPattern);
  return version;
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
  return { metadata, tags };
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
      return state;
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
    npm("publish", tarball, "--access", "public", "--tag", "next", "--provenance");
  }

  const consumer = mkdtempSync(join(process.env.RUNNER_TEMP, "grow-api-next-install-"));
  const { metadata, tags } = await waitForPublication(version, integrity, {
    verify: () => verifyRegistryInstall(consumer, { version, integrity, sourceSha: process.env.GITHUB_SHA }),
  });
  process.stdout.write(`Verified ${packageName}@${version} (${integrity}), next=${tags.next}, provenance=${metadata.dist.attestations.url}\n`);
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
  const [command, tarball] = process.argv.slice(2);
  if (command === "prepare" || command === "version") {
    const manifest = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"));
    if (command === "version") {
      const metadata = await readRegistry(packageUrl);
      const version = selectVersion(metadata, manifest.version, process.env.GITHUB_SHA, (ancestor, descendant) => {
        const result = spawnSync("git", ["merge-base", "--is-ancestor", ancestor, descendant], { stdio: "inherit" });
        if (result.error) throw result.error;
        if (result.status !== 0 && result.status !== 1) throw new Error("Could not compare prerelease source commits");
        return result.status === 0;
      });
      if (version === null) process.stderr.write("A newer develop commit has already been published to next\n");
      else process.stdout.write(`${version}\n`);
    } else {
      validateDispatch(process.env, manifest.version);
    }
  } else if (command === "publish" && tarball) {
    await publish(tarball, process.env.VERSION, process.env.EXPECTED_INTEGRITY);
  } else {
    throw new Error("Usage: next.mjs version | prepare | publish <tarball>");
  }
}
