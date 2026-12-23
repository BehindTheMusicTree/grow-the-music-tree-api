import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { renderRootContract } from "../release/root-contract.mjs";

const script = fileURLToPath(new URL("../release/root-contract.mjs", import.meta.url));
const jazz = { tmtId: "tmtg_d9ap92jedt", name: "Jazz", role: "global" };
const blues = { tmtId: "tmtg_gma585mc9s", name: "Blues", role: "global" };
const world = { tmtId: "tmtg_bz9a7g6k3w", name: "world music", role: "world" };
const response = {
  revision: "56dc4725-affe-41b6-b5a6-b5bf5376a8da",
  curationExportedOn: "2026-12-15T21:54:51.664935Z",
  roots: [jazz, blues, world],
  missingRoots: [],
  unexpectedRoots: [],
};
const expected = `{
  "schemaVersion": 1,
  "source": {
    "environment": "staging",
    "revision": "56dc4725-affe-41b6-b5a6-b5bf5376a8da",
    "curationExportedOn": "2026-12-15T21:54:51.664935Z"
  },
  "roots": [
    {
      "tmtId": "tmtg_d9ap92jedt",
      "name": "Jazz",
      "role": "global"
    },
    {
      "tmtId": "tmtg_gma585mc9s",
      "name": "Blues",
      "role": "global"
    },
    {
      "tmtId": "tmtg_bz9a7g6k3w",
      "name": "world music",
      "role": "world"
    }
  ]
}
`;

const render = (changes) => renderRootContract({ ...response, ...changes }, "staging");

test("renders exactly the expected file", () => {
  assert.deepEqual(render(), { content: expected, warnings: [] });
});

test("renders the same bytes for shuffled roots and keys", () => {
  const shuffled = [world, blues, jazz].map(({ tmtId, name, role }) => ({ role, name, tmtId }));
  assert.equal(render({ roots: shuffled }).content, expected);
  assert.equal(render().content, render().content);
});

test("excludes unexpected roots and warns about each", () => {
  const unexpected = { nodeId: "Q1378776", tmtId: "tmtg_kbhd8ty4bj", name: "music of Ireland" };
  const { content, warnings } = render({ unexpectedRoots: [unexpected] });
  assert.equal(content, expected);
  assert.deepEqual(warnings, ["unexpected root left out: music of Ireland (Q1378776)"]);
});

const refusals = [
  ["a missing root", { missingRoots: [{ nodeId: "Q8341", name: "Jazz" }] }, /missingRoots/],
  ["an absent missingRoots list", { missingRoots: undefined }, /missingRoots/],
  ["a null tmtId", { roots: [{ ...jazz, tmtId: null }, world] }, /tmtId/],
  ["a malformed tmtId", { roots: [{ ...jazz, tmtId: "tmtg_ILOU000000" }, world] }, /tmtId/],
  ["a duplicate tmtId", { roots: [jazz, { ...blues, tmtId: jazz.tmtId }, world] }, /Duplicate/],
  ["an unknown role", { roots: [jazz, world, { ...blues, role: "regional" }] }, /role/],
  ["an empty name", { roots: [{ ...jazz, name: "" }, world] }, /name/],
  ["no global root", { roots: [world] }, /global/],
  ["no world root", { roots: [jazz, blues] }, /world/],
  ["two world roots", { roots: [jazz, world, { ...blues, role: "world" }] }, /world/],
  ["an absent revision", { revision: undefined }, /revision/],
  ["an absent curation date", { curationExportedOn: null }, /curationExportedOn/],
];

for (const [label, changes, message] of refusals) {
  test(`refuses ${label}`, () => assert.throws(() => render(changes), message));
}

test("refuses an unknown environment", () => {
  assert.throws(() => renderRootContract(response, "local"), /environment/);
});

test("the command writes the file, and writes nothing on a refusal", (context) => {
  const directory = mkdtempSync(join(tmpdir(), "root-contract-"));
  context.after(() => rmSync(directory, { recursive: true }));
  mkdirSync(join(directory, "release"));
  const copy = join(directory, "release", "root-contract.mjs");
  copyFileSync(script, copy);
  const file = join(directory, "root-contract.json");
  const run = (input) => spawnSync(process.execPath, [copy, "--environment", "staging"], { input, encoding: "utf8" });

  for (const input of ["not json", JSON.stringify({ ...response, roots: [jazz] })]) {
    assert.notEqual(run(input).status, 0);
    assert.equal(existsSync(file), false);
  }
  assert.equal(run(JSON.stringify(response)).status, 0);
  assert.equal(readFileSync(file, "utf8"), expected);
});

test("the committed file passes the same validation", () => {
  const committed = readFileSync(new URL("../root-contract.json", import.meta.url), "utf8");
  const { source, roots } = JSON.parse(committed);
  const { environment, ...provenance } = source;
  const rendered = renderRootContract({ ...provenance, roots, missingRoots: [], unexpectedRoots: [] }, environment);
  assert.equal(rendered.content, committed);
});
