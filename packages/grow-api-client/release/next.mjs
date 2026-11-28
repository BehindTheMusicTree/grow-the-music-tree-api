import { execFileSync } from "node:child_process";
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
        statement.subject?.some(({ digest }) => digest?.sha512 === sha512) &&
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
  if (command === "prepare") {
    const manifest = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"));
    validateDispatch(process.env, manifest.version);
  } else if (command === "publish" && tarball) {
    await publish(tarball, process.env.VERSION, process.env.EXPECTED_INTEGRITY);
  } else {
    throw new Error("Usage: next.mjs prepare | publish <tarball>");
  }
}
