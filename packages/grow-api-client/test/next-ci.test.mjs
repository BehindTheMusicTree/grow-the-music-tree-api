import assert from "node:assert/strict";
import { test } from "node:test";
import { observeCI } from "../release/next-ci.mjs";

const repository = "BehindTheMusicTree/grow-the-music-tree-api";
const b = "b".repeat(40);
const c = "c".repeat(40);
const push = (head_sha, fields = {}) => ({
  event: "push", head_branch: "develop", head_sha,
  head_repository: { full_name: repository },
  status: "completed", conclusion: "success", ...fields,
});
const event = (sha, fields) => ({ workflow_run: push(sha, fields) });
const publisher = (fields) => push(b, { id: 123, run_attempt: 1, html_url: "https://example.com/123", ...fields });
const deferred = [{
  name: "Check develop CI",
  conclusion: "success",
  steps: [{ name: "Defer until develop CI succeeds", conclusion: "success" }],
}];
const noChange = [
  { name: "build", conclusion: "success" },
  { name: "publish", conclusion: "skipped" },
];
const published = [{ name: "publish", conclusion: "success" }];

function fixture() {
  const runs = new Map();
  const set = (workflow, sha, value) => runs.set(`${workflow}:${sha}`, value);
  const green = (sha) => {
    for (const workflow of ["validate.yml", "perf.yml"]) set(workflow, sha, [push(sha)]);
  };
  const messages = [];
  const requests = [];
  const actions = {
    async pushRuns(workflow, sha) {
      return runs.get(`${workflow}:${sha}`) ?? [];
    },
    async hasObserver() { return true; },
    async jobs() { return published; },
    async rerun(id) { requests.push(id); },
  };
  const observe = (notice, options) =>
    observeCI(notice, { actions, repository, report: (line) => messages.push(line), pause: async () => {}, ...options });
  return { actions, set, green, observe, requests, messages };
}

test("only same-SHA successful develop pushes trigger recovery", async () => {
  const { set, green, observe, requests } = fixture();
  set("validate.yml", b, [push(b)]);
  set("perf.yml", c, [push(c)]);
  await observe(event(b));
  await observe(event(c));
  for (const state of [{ status: "in_progress" }, { conclusion: "failure" }, { conclusion: "cancelled" }]) {
    set("perf.yml", b, [push(b, state)]);
    await observe(event(b));
  }
  green(b);
  for (const fields of [
    { event: "pull_request" }, { head_repository: { full_name: "fork/grow-the-music-tree-api" } },
    { head_branch: "main" }, { conclusion: "failure" },
  ]) await observe(event(b, fields));
  assert.deepEqual(requests, []);
});

test("green rerun recovers an evicted B push while C is red, even with duplicate notifications", async () => {
  const { actions, set, green, observe, requests } = fixture();
  green(b);
  green(c);
  set("perf.yml", c, [push(c, { conclusion: "failure" })]);
  await observe(event(c));
  let polls = 0;
  const pause = async () => {
    polls++;
    if (polls === 1) set("api-client-next.yml", b, [publisher({ conclusion: "cancelled" })]);
    if (polls === 2) set("api-client-next.yml", b, [publisher({ conclusion: "cancelled", run_attempt: 2 })]);
    if (polls === 3) set("api-client-next.yml", b, [publisher({ run_attempt: 3 })]);
  };
  actions.jobs = async (_id, attempt) => attempt === 3 ? published : [];
  await observe(event(b), { pause, attempts: 5 });
  await observe(event(b));
  await observe(event(c));
  assert.deepEqual(requests, [123, 123]);
});

test("a concurrent rerun is observed and a no-change attempt completes recovery", async () => {
  const { actions, set, green, observe, messages } = fixture();
  green(b);
  set("api-client-next.yml", b, [publisher()]);
  actions.jobs = async (_id, attempt) => attempt === 1 ? deferred : noChange;
  actions.rerun = async () => {
    set("api-client-next.yml", b, [publisher({ run_attempt: 2 })]);
    throw new Error("HTTP 409");
  };
  await observe(event(b));
  assert.match(messages.at(-1), /inputs already covered/);
});

test("recovery retries when the completed CI run is temporarily unavailable", async () => {
  const { actions, set, green, observe, requests } = fixture();
  green(b);
  set("api-client-next.yml", b, [publisher()]);
  const pushRuns = actions.pushRuns;
  let reads = 0;
  actions.pushRuns = async (workflow, sha) => {
    if (workflow === "perf.yml" && ++reads === 1) throw new Error("HTTP 503");
    if (workflow === "perf.yml" && reads === 2) return [push(sha, { status: "in_progress" })];
    return pushRuns(workflow, sha);
  };
  actions.jobs = async (_id, attempt) => attempt === 1 ? deferred : published;
  actions.rerun = async (id) => {
    requests.push(id);
    set("api-client-next.yml", b, [publisher({ run_attempt: 2 })]);
  };
  await observe(event(b));
  assert.deepEqual(requests, [123]);
});

test("a publisher failure requires operator recovery and missing runs time out", async () => {
  const { actions, set, green, observe, requests } = fixture();
  green(b);
  await assert.rejects(observe(event(b), { attempts: 2 }), /Timed out/);
  set("api-client-next.yml", b, [publisher({ conclusion: "failure" })]);
  await assert.rejects(observe(event(b)), /concluded failure/);
  assert.deepEqual(requests, []);
  set("api-client-next.yml", b, [publisher()]);
  actions.jobs = async () => deferred;
  let retries = 0;
  actions.rerun = async () => {
    retries++;
    throw new Error("HTTP 403");
  };
  await assert.rejects(observe(event(b)), /HTTP 403/);
  assert.equal(retries, 3);
});
