# @behindthemusictree/grow-api

TypeScript types and Zod 4 validators for the grow API. The package uses ESM and leaves HTTP requests to the application.

```ts
import {
  knownOrFallback,
  zHistoryAction,
  zV1GenresHistoryListResponse,
} from "@behindthemusictree/grow-api";

const entries = zV1GenresHistoryListResponse.parse(await response.json());
const actions = entries.map(({ action }) =>
  knownOrFallback(action, zHistoryAction.options, "other"),
);
```

Operation response schemas accept new object properties and preserve unknown string enum values. Use the operation response type for the resulting data and its corresponding schema to parse the wire payload. For known values or closed enums, import the original component schema.

Adding response fields or enum values is compatible. To rename a field, ship both names, deprecate the old one, and migrate consumers before removing it in a coordinated breaking release. A newly required request field or narrower accepted input is also a breaking change.

## Develop

From this directory, run `pnpm install --frozen-lockfile`, `pnpm generate`, `pnpm build`, and `pnpm test` on Node 26. Commit the generated files with each OpenAPI change. The test fixtures come from the API’s wire contract tests. Zod readers validate the generated representation. The source OpenAPI document defines the full schema, including conditional JSON Schema constraints.

## Release

This package has a separate changelog and `api-client-v` tags. The unpublished `0.0.0` baseline lets the release policy create a tag on the first approved version bump. The release workflow builds and tests the tagged source, then publishes the checked tarball through npm Trusted Publishing with provenance. Configure the npm trusted publisher for the `BehindTheMusicTree/grow-the-music-tree-api` repository, workflow `release-tag.yml`, and environment `npm`. Coordinate the initial package registration with the npm organization owner before cutting the first release.
