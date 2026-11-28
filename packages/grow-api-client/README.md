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

### Staging prereleases

A push to `develop` that changes `packages/grow-api-client/`, `openapi.yaml` or the packaged license queues a prerelease. The workflow waits for **Test** and **Perf** to pass on that commit, selects the next available `-next.N` version, and tests and hashes the tarball before publishing under `next`. When the tracked stable version reaches the current prerelease line, the following prerelease starts the next minor line. A retry for the same source commit reuses its version.

#### Manual build or publication

Dispatch **Grow API client prerelease** (`api-client-next.yml`) on `develop` with a version such as `0.1.0-next.0`. The core version must be above the tracked stable version. The default build-only run sets the version in its runner checkout, regenerates and tests the package, and uploads the tested tarball. Use the version, commit SHA, and SHA-512 integrity from the build summary for release approval. Frontend staging pins the approved prerelease by exact version.

After approval, dispatch the same version with `publish` enabled and supply the approved SHA and integrity. The job waits for registry metadata and the `next` tag to propagate, then uses `npm audit signatures` to verify that the installed artifact's signed SLSA provenance identifies the approved bytes and source commit. A historical retry verifies the existing release and leaves the newer tag in place. The publisher uses the `npm-next` environment restricted to `develop`. Configure npm Trusted Publishing for `BehindTheMusicTree/grow-the-music-tree-api`, workflow `api-client-next.yml`, environment `npm-next`, with direct publish enabled before the next approved automated candidate. A new publisher binding has two days to complete its first publish.

If the package name is still unregistered, an npm organization maintainer verifies the approved build-only tarball's SHA-512 and publishes that file with interactive 2FA.

```sh
npm publish ./behindthemusictree-grow-api-0.1.0-next.0.tgz \
  --registry=https://registry.npmjs.org --access public --tag next
```

After bootstrap, check the registry integrity, the `next` and `latest` tags, and a clean install of the exact version. Record the CI artifact digest for this interactive release. npm may assign `latest` during bootstrap. Subsequent prereleases publish under `next`. GitHub OIDC provenance starts with the first CI publication.
