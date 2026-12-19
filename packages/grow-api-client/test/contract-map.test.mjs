import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { buildContractMap } from "../release/contract-map.mjs";

const planFile = ".github/api-client-release-plan.json";
const plan = { apiVersion: "19.0.0", reason: "Breaking graph contract" };

function repository(t) {
  const directory = mkdtempSync(join(process.env.RUNNER_TEMP ?? tmpdir(), "contract-map-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const git = (...args) => execFileSync("git", ["-C", directory, ...args], { encoding: "utf8" }).trim();
  git("init", "-q");
  git("config", "user.name", "Test");
  git("config", "user.email", "test@example.com");
  git("config", "commit.gpgsign", "false");
  const commit = (file, content) => {
    mkdirSync(join(directory, file, ".."), { recursive: true });
    writeFileSync(join(directory, file), content);
    git("add", "--all");
    git("commit", "-qm", file);
    return git("rev-parse", "HEAD");
  };
  return { directory, git, commit };
}

test("the stable contract map lists the sources since the previous stable tag and the planned file", (t) => {
  const { directory, git, commit } = repository(t);
  commit("a.txt", "one");
  const previous = commit("a.txt", "two");
  git("tag", "api-client-v18.0.1", previous);
  const third = commit("a.txt", "three");
  const second = commit("a.txt", "four");
  const planned = commit(planFile, JSON.stringify(plan));
  const planBlob = git("rev-parse", `${planned}:${planFile}`);
  git("tag", "api-client-v19.0.0", planned);

  const map = buildContractMap({ directory, tag: "api-client-v19.0.0", plan, graphContractVersion: 9 });
  assert.deepEqual(map, {
    apiVersion: "19.0.0",
    graphContractVersion: 9,
    plannedFrom: planBlob,
    baseTag: "api-client-v18.0.1",
    base: previous,
    sources: [third, second, planned],
  });
});

test("the first stable map starts at the commit that introduced the plan", (t) => {
  const { directory, git, commit } = repository(t);
  commit("a.txt", "one");
  const introduced = commit(planFile, JSON.stringify(plan));
  const later = commit("a.txt", "two");
  git("tag", "api-client-v19.0.0", later);

  const map = buildContractMap({ directory, tag: "api-client-v19.0.0", plan });
  assert.equal(map.baseTag, null);
  assert.equal(map.base, introduced);
  assert.deepEqual(map.sources, [later]);
});

test("the stable map refuses a tag whose version differs from the plan", (t) => {
  const { directory, git, commit } = repository(t);
  git("tag", "api-client-v19.0.0", commit(planFile, JSON.stringify(plan)));
  assert.throws(
    () => buildContractMap({ directory, tag: "api-client-v19.1.0", plan }),
    /does not match the planned API version 19.0.0/,
  );
});
