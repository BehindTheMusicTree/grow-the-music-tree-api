import assert from "node:assert/strict";
import { test } from "node:test";
import {
  checkVerifiedProvenance,
  publicationDecision,
  selectVersion,
  readPublication,
  validateDispatch,
  waitForPublication,
} from "../release/next.mjs";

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
    : Response.json({ "dist-tags": { next: "0.1.0-next.9" } });
  assert.deepEqual(await readPublication(version, request), { metadata: null, tags: { next: "0.1.0-next.9" } });
  assert.deepEqual(await readPublication(version, async () => new Response(null, { status: 404 })), {
    metadata: null,
    tags: undefined,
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
      if (!url.endsWith(version)) return Response.json({ "dist-tags": tags });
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
    : Response.json({ "dist-tags": { next } });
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
  assert.equal(selectVersion(metadata, "0.0.0", "second"), "0.1.0-next.3");
  assert.equal(selectVersion(metadata, "0.0.0", "first"), "0.1.0-next.2");
  assert.equal(selectVersion(metadata, "0.1.0", "second"), "0.2.0-next.0");
  assert.throws(() => selectVersion(null, "0.0.0", "first"), /bootstrap prerelease/);
});

test("an older queued source does not supersede the current next source", () => {
  const older = "a".repeat(40);
  const newer = "b".repeat(40);
  const metadata = {
    "dist-tags": { next: "0.1.0-next.2" },
    versions: { "0.1.0-next.2": { growApiSource: newer } },
  };
  assert.equal(selectVersion(metadata, "0.0.0", older, (ancestor, descendant) => {
    assert.equal(ancestor, older);
    assert.equal(descendant, newer);
    return true;
  }), null);
  assert.equal(selectVersion(metadata, "0.0.0", newer), "0.1.0-next.2");
});
