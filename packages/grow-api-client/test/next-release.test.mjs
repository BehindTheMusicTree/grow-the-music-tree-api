import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import {
  assertAboveStable,
  assertLatestUnchanged,
  checkVerifiedProvenance,
  decideBuild,
  nextSource,
  requirePublishableSource,
  publicationDecision,
  selectVersion,
  readPublication,
  stampManifest,
  validateDispatch,
  waitForPublication,
} from "../release/next.mjs";
import { parseReleasePlan, readReleasePlan } from "../release/plan.mjs";

function history(t) {
  const directory = mkdtempSync(join(process.env.RUNNER_TEMP ?? tmpdir(), "next-history-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const git = (...args) => execFileSync("git", ["-C", directory, ...args], { encoding: "utf8" }).trim();
  git("init", "-q");
  git("config", "user.name", "Test");
  git("config", "user.email", "test@example.com");
  git("config", "commit.gpgsign", "false");
  const client = "packages/grow-api-client/client.js";
  mkdirSync(join(directory, "packages/grow-api-client"), { recursive: true });
  const commit = (file, content) => {
    if (content === null) rmSync(join(directory, file));
    else writeFileSync(join(directory, file), content);
    git("add", "--all");
    git("commit", "-qm", file);
    return git("rev-parse", "HEAD");
  };
  return { directory, git, client, commit };
}

const growApi = { apiVersion: "19.0.0", contractVersion: 9, provisional: true };

test("a pushed SHA whose run is missing publishes the pending client changes once", (t) => {
  const { directory, git, client, commit } = history(t);
  const a = commit(client, "old");
  const b = commit(client, "new");
  const c = commit("settings.py", "changed");
  const d = commit("settings.py", "changed again");
  const packument = {
    "dist-tags": { next: "19.0.0-next.2" },
    versions: { "19.0.0-next.2": { growApiSource: a, growApi } },
  };
  const decide = (sha, retry = false) => decideBuild(packument, plan, sha, { directory, retry });
  const published = [];
  const run = (sha) => {
    const { action, version } = decide(sha);
    if (action !== "publish") return;
    published.push({ version, sha, client: git("show", `${sha}:${client}`) });
    packument.versions[version] = { growApiSource: sha, growApi };
    packument["dist-tags"].next = version;
  };
  run(c);
  assert.deepEqual(decide(d), { action: "skip", reason: decide(d).reason });
  run(d);
  run(b);
  assert.deepEqual(published, [{ version: "19.0.0-next.3", sha: c, client: "new" }]);
  assert.deepEqual(decide(c, true), { action: "verify", version: "19.0.0-next.3" });
});

const version = "0.1.0-next.10";
const integrity = `sha512-${"A".repeat(86)}==`;
const sha = "a".repeat(40);
const plan = { apiVersion: "19.0.0", contractVersion: 9, reason: "Breaking graph contract" };
const dispatch = { GITHUB_REF: "refs/heads/develop", GITHUB_SHA: sha, VERSION: "19.0.0-next.10" };
const approved = { PUBLISH: "true", EXPECTED_SHA: sha, EXPECTED_INTEGRITY: integrity };
const metadata = { dist: { integrity } };
const candidate = { version, integrity, metadata: null, tags: undefined };

test("build only validates a canonical prerelease for the planned API version", () => {
  assert.doesNotThrow(() => validateDispatch(dispatch, plan));
  for (const VERSION of [undefined, "", "19.0.0", "019.0.0-next.10", "19.0.0-next.01", "19.0.0-next.10\n"]) {
    assert.throws(() => validateDispatch({ ...dispatch, VERSION }, plan), /Unexpected version/);
  }
  assert.throws(() => validateDispatch({ ...dispatch, VERSION: "19.1.0-next.0" }, plan), /must target the planned API version 19.0.0/);
});

test("only develop can build, and publishing requires the approved SHA and integrity", () => {
  for (const GITHUB_REF of ["refs/heads/main", "refs/tags/develop"]) {
    assert.throws(() => validateDispatch({ ...dispatch, GITHUB_REF }, plan), /Unexpected workflow ref/);
  }
  assert.doesNotThrow(() => validateDispatch({ ...dispatch, ...approved }, plan));
  for (const EXPECTED_SHA of [undefined, "", "b".repeat(40)]) {
    assert.throws(() => validateDispatch({ ...dispatch, ...approved, EXPECTED_SHA }, plan), /differs from event SHA/);
  }
  assert.throws(
    () => validateDispatch({ ...dispatch, ...approved, EXPECTED_INTEGRITY: "" }, plan),
    /Expected a SHA-512 integrity/,
  );
});

test("a missing version can publish ahead of next but cannot regress it", () => {
  assert.equal(publicationDecision(candidate), "publish");
  assert.equal(publicationDecision({ ...candidate, tags: { next: "0.1.0-next.9" } }), "publish");
  for (const next of [version, "0.1.0-next.11", "0.2.0-next.0"]) {
    assert.throws(() => publicationDecision({ ...candidate, tags: { next } }), /Cannot publish missing version/);
  }
});

test("a same-version retry verifies matching bytes and keeps a newer next tag", () => {
  for (const next of [version, "0.1.0-next.11"]) {
    assert.equal(publicationDecision({ ...candidate, metadata, tags: { next } }), "verify");
  }
  assert.throws(() => publicationDecision({ ...candidate, metadata: { dist: { integrity: "other" } } }), /other, expected sha512/);
  assert.throws(() => publicationDecision({ ...candidate, metadata, tags: { next: "0.1.0-next.9" } }), /has next at 0.1.0-next.9/);
  assert.throws(() => publicationDecision({ ...candidate, metadata }), /has next at \(missing\)/);
  assert.throws(() => publicationDecision({ ...candidate, metadata, tags: { next: version, latest: version } }), /latest tag already points/);
});

test("registry absence is explicit and registry errors prevent a publish decision", async () => {
  const request = async (url) => url.endsWith(version)
    ? new Response(null, { status: 404 })
    : Response.json({ "dist-tags": { next: "0.1.0-next.9" }, versions: { "0.1.0-next.9": metadata } });
  assert.deepEqual(await readPublication(version, request), {
    metadata: null, tags: { next: "0.1.0-next.9" }, next: { version: "0.1.0-next.9", entry: metadata },
  });
  assert.deepEqual(await readPublication(version, async () => new Response(null, { status: 404 })), {
    metadata: null,
    tags: undefined,
    next: undefined,
  });
  await assert.rejects(readPublication(version, async () => new Response(null, { status: 503 })), /HTTP 503/);
  await assert.rejects(readPublication(version, async () => Response.json({})), /missing its dist-tags/);
});

test("publication waits for the version, next tag, and provenance to propagate", async () => {
  const attested = { dist: { integrity, attestations: { url: "https://registry.npmjs.org/attestations" } } };
  const older = { next: "0.1.0-next.9" };
  const current = { next: version };
  for (const sequence of [
    [[attested, older], [attested, current], [attested, current]],
    [[null, current], [metadata, current], [attested, current], [attested, current]],
  ]) {
    const states = sequence.values();
    let [observedMetadata, tags] = states.next().value;
    const request = async (url) => {
      if (!url.endsWith(version)) return Response.json({ "dist-tags": tags, versions: { [tags.next]: metadata } });
      return observedMetadata ? Response.json(observedMetadata) : new Response(null, { status: 404 });
    };
    const pause = async () => { [observedMetadata, tags] = states.next().value; };
    let checks = 0;
    const verify = () => ++checks === 2;
    assert.deepEqual(await waitForPublication(version, integrity, { request, pause, verify }), {
      metadata: attested,
      tags: current,
    });
    assert.equal(states.next().done, true);
  }
});

test("publication reports the last tag on timeout and fails immediately on bad integrity or HTTP errors", async () => {
  const next = "0.1.0-next.9";
  const requestFor = (response) => async (url) => url.endsWith(version)
    ? response
    : Response.json({ "dist-tags": { next }, versions: { [next]: metadata } });
  await assert.rejects(
    waitForPublication(version, integrity, { request: requestFor(Response.json(metadata)), attempts: 1 }),
    /next=0\.1\.0-next\.9/,
  );
  const pause = () => assert.fail("Invalid registry state must fail before retrying");
  await assert.rejects(
    waitForPublication(version, integrity, { request: requestFor(Response.json({ dist: { integrity: "other" } })), pause }),
    /other, expected sha512/,
  );
  await assert.rejects(
    waitForPublication(version, integrity, { request: requestFor(new Response(null, { status: 503 })), pause }),
    /HTTP 503/,
  );
});

test("npm audit must verify provenance for the approved prerelease bytes and source", () => {
  const provenanceType = "https://slsa.dev/provenance/v1";
  const sha512 = "0".repeat(128);
  const bundles = ({
    predicateType = provenanceType,
    digest = sha512,
    extraSubjects = [],
    sourceSha = sha,
    workflowPath = ".github/workflows/api-client-next.yml",
  } = {}) => [{
    predicateType: provenanceType,
    bundle: {
      dsseEnvelope: {
        payload: Buffer.from(JSON.stringify({
          predicateType,
          subject: [{ digest: { sha512: digest } }, ...extraSubjects],
          predicate: {
            buildDefinition: {
              externalParameters: { workflow: { path: workflowPath } },
              resolvedDependencies: [{
                uri: "git+https://github.com/BehindTheMusicTree/grow-the-music-tree-api@refs/heads/develop",
                digest: { gitCommit: sourceSha },
              }],
            },
          },
        })).toString("base64"),
      },
    },
  }];
  const attestationBundles = bundles();
  const verified = { name: "@behindthemusictree/grow-api", version, attestationBundles };
  const expected = { version, integrity, sourceSha: sha };
  checkVerifiedProvenance({ verified: [verified] }, expected);
  for (const audit of [
    {},
    { verified: [{ ...verified, version: "0.1.0-next.9" }] },
    { verified: [{ ...verified, name: "other" }] },
    { verified: [{ ...verified, attestationBundles: bundles({ predicateType: "https://github.com/npm/attestation/tree/main/specs/publish/v0.1" }) }] },
    { verified: [{ ...verified, attestationBundles: bundles({ digest: "1".repeat(128) }) }] },
    { verified: [{ ...verified, attestationBundles: bundles({
      digest: "1".repeat(128),
      extraSubjects: [{ digest: { sha512 } }],
    }) }] },
    { verified: [{ ...verified, attestationBundles: bundles({ sourceSha: "b".repeat(40) }) }] },
    { verified: [{ ...verified, attestationBundles: bundles({ workflowPath: ".github/workflows/release-tag.yml" }) }] },
  ]) {
    assert.throws(() => checkVerifiedProvenance(audit, expected), /did not verify SLSA provenance/);
  }
});

test("automatic versions use the planned API version and reserve its published suffixes", () => {
  const metadata = {
    "dist-tags": { next: "19.0.0-next.1", latest: "18.0.1" },
    versions: {
      "18.0.1": {},
      "19.0.0-next.1": {},
      "19.0.0-next.2": { growApiSource: "first" },
    },
  };
  assert.equal(selectVersion(metadata, plan), "19.0.0-next.3");
  assert.equal(selectVersion(metadata, { ...plan, apiVersion: "19.1.0" }), "19.1.0-next.0");
});

test("package inputs include the schema, license and removed files", (t) => {
  const { directory, client, commit } = history(t);
  const a = commit(client, "old");
  const version = "19.0.0-next.2";
  const packument = { "dist-tags": { next: version }, versions: { [version]: { growApiSource: a, growApi } } };
  const decide = (sha) => decideBuild(packument, plan, sha, { directory });
  for (const [path, content] of [["LICENSE", "license"], ["openapi.yaml", "schema"], [client, null]]) {
    const candidate = commit(path, content);
    assert.equal(decide(candidate).action, "publish");
    packument.versions[version].growApiSource = candidate;
  }
});

test("only the attested bootstrap digest can stand in for a missing source", () => {
  const version = "0.1.0-next.1";
  const integrity = "sha512-mwZuNd+ULDzOXrIEHLW8VJovqRh4s3a467AGdKgXy319nQgQVESOa06B3wc5WSLLx4bhIC5jUy3KODfWsd5zbw==";
  const next = { version, entry: { dist: { integrity } } };
  assert.equal(nextSource(next), "deaea94de2c4518a18ee3b29294ca513e6f2dd83");
  assert.throws(() => nextSource({ ...next, version: "0.1.0-next.2" }), /no usable source SHA/);
  assert.throws(() => nextSource({ ...next, entry: { dist: { integrity: "wrong" } } }), /no usable source SHA/);
  assert.throws(() => nextSource(undefined), /bootstrap prerelease/);
});

test("manual publishing rejects older and divergent SHAs and unavailable objects", (t) => {
  const { directory, git, client, commit } = history(t);
  const a = commit(client, "old");
  const b = commit(client, "new");
  git("checkout", "--detach", a);
  const divergent = commit(client, "divergent");
  const next = { version: "0.1.0-next.2", entry: { growApiSource: b } };
  assert.throws(() => requirePublishableSource(a, next, directory), /older than/);
  assert.throws(() => requirePublishableSource(divergent, next, directory), /divergent histories/);
  assert.throws(() => requirePublishableSource("0".repeat(40), next, directory), /cat-file.*failed/);
  assert.doesNotThrow(() => requirePublishableSource(b, next, directory));
});

function entry(version, growApiSource, apiVersion, contractVersion) {
  return { version, growApiSource, growApi: { apiVersion, contractVersion, provisional: true } };
}

test("a release plan names the API version and contract version and nothing else", () => {
  const valid = { apiVersion: "19.0.0", contractVersion: 9, reason: "Breaking graph contract" };
  assert.deepEqual(parseReleasePlan(JSON.stringify(valid)), valid);
  for (const patch of [
    { apiVersion: "19.0" },
    { apiVersion: "19.0.0-next.1" },
    { contractVersion: "9" },
    { contractVersion: 0 },
    { reason: "" },
    { extra: true },
  ]) {
    assert.throws(() => parseReleasePlan(JSON.stringify({ ...valid, ...patch })), /Invalid release plan/);
  }
  assert.throws(() => parseReleasePlan(JSON.stringify({ contractVersion: 9, reason: "x" })), /Invalid release plan/);
});

test("a missing release plan refuses publication instead of guessing a version", (t) => {
  const directory = mkdtempSync(join(tmpdir(), "plan-missing-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  assert.throws(() => readReleasePlan(directory), /Missing \.github\/api-client-release-plan\.json: publication refused/);
});

test("successive develop commits publish next.N and skip commits that leave package inputs unchanged", (t) => {
  const { directory, client, commit } = history(t);
  commit(client, "first");
  const b = commit(client, "second");
  const unrelated = commit("settings.py", "unrelated");
  const c = commit(client, "third");
  const metadata = {
    "dist-tags": { next: "19.0.0-next.0" },
    versions: { "19.0.0-next.0": entry("19.0.0-next.0", b, "19.0.0", 9) },
  };
  assert.deepEqual(decideBuild(metadata, plan, c, { directory }), { action: "publish", version: "19.0.0-next.1" });
  assert.deepEqual(decideBuild(metadata, plan, unrelated, { directory }), {
    action: "skip",
    reason: "Package inputs match npm next",
  });
});

test("a retried run verifies the prerelease already built from its source", (t) => {
  const { directory, client, commit } = history(t);
  const a = commit(client, "first");
  const b = commit(client, "second");
  const metadata = {
    "dist-tags": { next: "19.0.0-next.1" },
    versions: {
      "19.0.0-next.0": entry("19.0.0-next.0", a, "19.0.0", 9),
      "19.0.0-next.1": entry("19.0.0-next.1", b, "19.0.0", 9),
    },
  };
  assert.deepEqual(decideBuild(metadata, plan, b, { directory, retry: true }), {
    action: "verify",
    version: "19.0.0-next.1",
  });
});

test("retargeting the planned API or contract version publishes even without source changes", (t) => {
  const { directory, client, commit } = history(t);
  const a = commit(client, "first");
  const metadata = {
    "dist-tags": { next: "19.0.0-next.0" },
    versions: { "19.0.0-next.0": entry("19.0.0-next.0", a, "19.0.0", 9) },
  };
  assert.deepEqual(decideBuild(metadata, { ...plan, apiVersion: "19.1.0" }, a, { directory }), {
    action: "publish",
    version: "19.1.0-next.0",
  });
  assert.deepEqual(decideBuild(metadata, { ...plan, contractVersion: 10 }, a, { directory }), {
    action: "publish",
    version: "19.0.0-next.1",
  });
});

test("a bootstrap next without a growApi target is retargeted to the planned version", (t) => {
  const { directory, client, commit } = history(t);
  const a = commit(client, "first");
  const metadata = {
    "dist-tags": { next: "0.1.0-next.51" },
    versions: { "0.1.0-next.51": { growApiSource: a } },
  };
  assert.deepEqual(decideBuild(metadata, plan, a, { directory }), { action: "publish", version: "19.0.0-next.0" });
});

test("a planned version cannot reuse a published stable version", (t) => {
  const { directory, client, commit } = history(t);
  const a = commit(client, "first");
  const metadata = {
    "dist-tags": { next: "19.0.0-next.0", latest: "19.0.0" },
    versions: { "19.0.0": {}, "19.0.0-next.0": entry("19.0.0-next.0", a, "19.0.0", 9) },
  };
  assert.throws(() => assertAboveStable(plan.apiVersion, metadata), /must be above the published stable 19.0.0/);
  assert.throws(() => decideBuild(metadata, plan, a, { directory }), /must be above the published stable 19.0.0/);
});

test("a prerelease publication leaves the latest tag where it was", () => {
  assert.doesNotThrow(() => assertLatestUnchanged({ latest: "18.0.1" }, { latest: "18.0.1" }));
  assert.throws(
    () => assertLatestUnchanged({ latest: "18.0.1" }, { latest: "19.0.0-next.0" }),
    /latest tag moved from 18.0.1 to 19.0.0-next.0/,
  );
});

test("the prerelease manifest records the planned API version and contract version", () => {
  const manifest = stampManifest(
    { name: "@behindthemusictree/grow-api", version: "0.0.0" },
    { version: "19.0.0-next.1", sourceSha: sha, plan },
  );
  assert.deepEqual(manifest, {
    name: "@behindthemusictree/grow-api",
    version: "19.0.0-next.1",
    growApiSource: sha,
    growApi: { apiVersion: "19.0.0", contractVersion: 9, provisional: true },
  });
  assert.throws(
    () => stampManifest({ version: "0.0.0" }, { version: "19.1.0-next.0", sourceSha: sha, plan }),
    /does not match the planned API version 19.0.0/,
  );
});
