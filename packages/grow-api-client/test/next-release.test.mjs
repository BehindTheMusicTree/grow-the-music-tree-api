import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import {
  checkVerifiedProvenance,
  decideBuild,
  nextSource,
  requirePublishableSource,
  publicationDecision,
  selectVersion,
  readPublication,
  validateDispatch,
  waitForPublication,
} from "../release/next.mjs";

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

for (const [first, second] of [["Perf", "Test"], ["Test", "Perf"]]) {
  test(`the next green SHA publishes pending client changes once when ${first} finishes first`, (t) => {
    const { directory, git, client, commit } = history(t);
    const a = commit(client, "old");
    const b = commit(client, "new");
    const c = commit("settings.py", "changed");
    const d = commit("settings.py", "changed again");
    const packument = {
      "dist-tags": { next: "0.1.0-next.2" },
      versions: { "0.1.0-next.2": { growApiSource: a } },
    };
    const decide = (sha, retry = false) => decideBuild(packument, "0.0.0", sha, { directory, retry });
    const published = [];
    const checks = new Map();
    const complete = (sha, workflow, result) => {
      const results = checks.get(sha) ?? {};
      results[workflow] = result;
      checks.set(sha, results);
      if (results.Test !== "success" || results.Perf !== "success") return;
      const { action, version } = decide(sha);
      if (action !== "publish") return;
      published.push({ version, sha, client: git("show", `${sha}:${client}`) });
      packument.versions[version] = { growApiSource: sha };
      packument["dist-tags"].next = version;
    };
    complete(b, "Test", "success");
    complete(b, "Perf", "cancelled");
    complete(c, first, "success");
    assert.deepEqual(published, []);
    complete(c, second, "success");
    complete(c, "Perf", "success");
    complete(b, "Perf", "success");
    complete(d, "Test", "success");
    complete(d, "Perf", "success");
    assert.deepEqual(published, [{ version: "0.1.0-next.3", sha: c, client: "new" }]);
    assert.deepEqual(decide(c, true), { action: "verify", version: "0.1.0-next.3" });
  });
}

const version = "0.1.0-next.10";
const integrity = `sha512-${"A".repeat(86)}==`;
const sha = "a".repeat(40);
const dispatch = { GITHUB_REF: "refs/heads/develop", GITHUB_SHA: sha, VERSION: version };
const approved = { PUBLISH: "true", EXPECTED_SHA: sha, EXPECTED_INTEGRITY: integrity };
const metadata = { dist: { integrity } };
const candidate = { version, integrity, metadata: null, tags: undefined };

test("build only validates a canonical prerelease above the tracked stable version", () => {
  assert.doesNotThrow(() => validateDispatch(dispatch, "0.0.0"));
  for (const VERSION of [undefined, "", "0.1.0", "00.1.0-next.10", "0.1.0-next.01", "0.1.0-next.10\n"]) {
    assert.throws(() => validateDispatch({ ...dispatch, VERSION }, "0.0.0"), /Unexpected version/);
  }
  assert.throws(() => validateDispatch(dispatch, "0.1.0"), /must target a version above stable/);
  assert.throws(() => validateDispatch(dispatch, "0.1.1"), /must target a version above stable/);
});

test("only develop can build, and publishing requires the approved SHA and integrity", () => {
  for (const GITHUB_REF of ["refs/heads/main", "refs/tags/develop"]) {
    assert.throws(() => validateDispatch({ ...dispatch, GITHUB_REF }, "0.0.0"), /Unexpected workflow ref/);
  }
  assert.doesNotThrow(() => validateDispatch({ ...dispatch, ...approved }, "0.0.0"));
  for (const EXPECTED_SHA of [undefined, "", "b".repeat(40)]) {
    assert.throws(() => validateDispatch({ ...dispatch, ...approved, EXPECTED_SHA }, "0.0.0"), /differs from event SHA/);
  }
  assert.throws(
    () => validateDispatch({ ...dispatch, ...approved, EXPECTED_INTEGRITY: "" }, "0.0.0"),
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

test("automatic versions follow the current next line and reserve published suffixes", () => {
  const metadata = {
    "dist-tags": { next: "0.1.0-next.1", latest: "0.1.0-next.0" },
    versions: {
      "0.0.0-stage": {},
      "0.1.0-next.1": {},
      "0.1.0-next.2": { growApiSource: "first" },
    },
  };
  assert.equal(selectVersion(metadata, "0.0.0"), "0.1.0-next.3");
  assert.equal(selectVersion(metadata, "0.1.0"), "0.2.0-next.0");
});

test("package inputs include the schema, license and removed files", (t) => {
  const { directory, client, commit } = history(t);
  const a = commit(client, "old");
  const version = "0.1.0-next.2";
  const packument = { "dist-tags": { next: version }, versions: { [version]: { growApiSource: a } } };
  const decide = (sha) => decideBuild(packument, "0.0.0", sha, { directory });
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
