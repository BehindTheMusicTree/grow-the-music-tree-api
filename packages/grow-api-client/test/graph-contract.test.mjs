import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { graphContractVersion, readGraphContractVersion } from "../release/graph-contract.mjs";

const spec = (values) => ({ components: { schemas: { GenreGraph: { properties: { contractVersion: { enum: values } } } } } });

test("the graph contract version is the single value openapi.yaml pins on GenreGraph", () => {
  assert.equal(graphContractVersion(spec([9])), 9);
});

test("a missing, ambiguous or invalid graph contract refuses the build", () => {
  for (const invalid of [{}, spec(undefined), spec([]), spec([8, 9]), spec(["9"]), spec([0])]) {
    assert.throws(() => graphContractVersion(invalid), /must pin GenreGraph.contractVersion to one positive integer/);
  }
});

test("the committed openapi.yaml pins the genre kit graph contract", () => {
  const storage = readFileSync(
    new URL("../../genre-kit/src/the_music_tree_genre_kit/genre_graph/storage.py", import.meta.url),
    "utf8",
  );
  const kit = /^GRAPH_CONTRACT_VERSION = (\d+)$/m.exec(storage);
  assert.ok(kit, "GRAPH_CONTRACT_VERSION not found in the genre kit");
  assert.equal(readGraphContractVersion(), Number(kit[1]));
});
