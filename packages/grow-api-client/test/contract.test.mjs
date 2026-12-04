import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { test } from "node:test";
import * as z from "zod";
import {
  knownOrFallback,
  zGenreTreeImportNode,
  zArtistImportRow,
  zHiddenRegions,
  zSynthesizedOverviewAlerts,
  zHistoryAction,
  zRegionMapGenresResponse,
  zRegionMapIndexResponse,
  zV1PipelineImportsUnresolvedGenreTagsCreateResponse,
  zV1CurationExportRetrieveResponse,
  zV1GenealogyRetrieveResponse,
  zV1GenresHistoryListResponse,
  zV1GenrePlaylistsTreeListResponse,
  zV1LibrarySongsRetrieveResponse,
} from "@behindthemusictree/grow-api";

function fixture(name) {
  return JSON.parse(readFileSync(new URL(`../../../tests/fixtures/openapi/${name}.json`, import.meta.url)));
}

for (const [name, schema] of [
  ["genre-history", zV1GenresHistoryListResponse],
  ["genre-playlist-tree", zV1GenrePlaylistsTreeListResponse],
  ["song-without-album-or-video", zV1LibrarySongsRetrieveResponse],
  ["genealogy", zV1GenealogyRetrieveResponse],
  ["region-map", zRegionMapIndexResponse],
  ["hidden-regions", zHiddenRegions],
  ["synthesized-overview-alerts", zSynthesizedOverviewAlerts],
  ["curation-export", zV1CurationExportRetrieveResponse],
]) {
  test(`parses the ${name} wire fixture losslessly`, () => {
    const data = fixture(name);
    assert.deepEqual(schema.parse(data), data);
  });
}

test("history parsing tolerates a future action and extra fields", () => {
  const [known] = fixture("genre-history");
  const [first, future] = zV1GenresHistoryListResponse.parse([
    known,
    { ...known, action: "new_action", extraField: "added later" },
  ]);
  assert.equal(knownOrFallback(first.action, zHistoryAction.options, "other"), "created");
  assert.equal(future.action, "new_action");
  assert.equal(knownOrFallback(future.action, zHistoryAction.options, "other"), "other");
  assert.equal("extraField" in future, false);
  assert.equal(zHistoryAction.safeParse("new_action").success, false);
});

test("history parsing still validates its required fields", () => {
  const [entry] = fixture("genre-history");
  for (const patch of [{ action: 42 }, { action: null }, { actorPseudo: undefined }, { uuid: "invalid" }]) {
    assert.equal(zV1GenresHistoryListResponse.safeParse([{ ...entry, ...patch }]).success, false);
  }
});

test("region map parsing accepts a nested future kind and retains its bounding box", () => {
  const map = fixture("region-map");
  const [region] = map.regions;
  region.kind = "new_kind";
  region.futureField = { value: 42 };
  const [parsed] = zRegionMapIndexResponse.parse(map).regions;
  assert.equal(parsed.kind, "new_kind");
  assert.deepEqual(parsed.bbox, region.bbox);
});

test("an archived index retains its world, region, genre and hidden-region fields", () => {
  const map = fixture("region-map");
  const [region] = map.regions;
  region.drillable = true;
  region.genres = [{ itemId: "Q1", relation: "regional", rule: "origin" }];
  map.hiddenRegions = [{ id: "Q2", name: "Hidden", parentId: region.id }];
  assert.deepEqual(zRegionMapIndexResponse.parse(map), map);
  delete region.inheritedOverviewItemId;
  assert.deepEqual(zRegionMapIndexResponse.parse(map), map);
});

test("the region map lexicon remains readable by clients that expect wikidataId", () => {
  const legacySchema = z.array(z.object({
    wikidataId: z.string(),
    uuid: z.uuid(),
    name: z.string(),
    treeName: z.string(),
    genrePlaylistUuid: z.uuid().nullable(),
    isUmbrella: z.boolean(),
    viewsCount: z.int(),
  }));
  const legacyRow = {
    wikidataId: "LOCAL:region-q10690",
    uuid: "52f36b7f-321c-430d-add9-8ee961d0f817",
    name: "Music of the region",
    treeName: "regional",
    genrePlaylistUuid: null,
    isUmbrella: false,
    viewsCount: 0,
  };
  const response = [{ ...legacyRow, itemId: legacyRow.wikidataId }];

  assert.deepEqual(legacySchema.parse(response), [legacyRow]);
  assert.deepEqual(zRegionMapGenresResponse.parse(response), response);
});

test("nullable request enums accept null and reject unlisted strings", () => {
  const node = { name: "Jazz", side: null, overviewType: null, scene: null };
  assert.equal(zGenreTreeImportNode.safeParse(node).success, true);
  assert.equal(zGenreTreeImportNode.safeParse({ ...node, side: "future" }).success, false);
  assert.equal(zArtistImportRow.shape.type.safeParse(null).success, true);
  assert.equal(zArtistImportRow.shape.type.safeParse("future").success, false);
});

test("the alias report returns either an empty body or an import run", () => {
  const schema = zV1PipelineImportsUnresolvedGenreTagsCreateResponse;
  assert.equal(schema.parse(undefined), undefined);
  const run = { kind: "unresolved_genre_tags", importedOn: "2026-11-28T00:00:00Z", count: 1, skippedCount: null };
  assert.deepEqual(schema.parse(run), run);
  for (const value of [42, null, {}]) assert.equal(schema.safeParse(value).success, false);
});

test("no generated schema parses an integer as a bigint", () => {
  // JSON integers parse to numbers: a bigint schema rejects or coerces every value of its field.
  const zodDir = new URL("../src/generated/zod/", import.meta.url);
  const files = [
    new URL("../src/generated/zod.gen.ts", import.meta.url),
    ...readdirSync(zodDir).map((file) => new URL(file, zodDir)),
  ];
  const offenders = files.filter((file) => /\bz(\.coerce)?\.bigint\(|\bBigInt\(/.test(readFileSync(file, "utf8")));
  assert.deepEqual(offenders.map((file) => file.pathname), []);
});
