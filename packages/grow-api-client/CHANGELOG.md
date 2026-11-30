# Changelog

## [Unreleased]

- Split Zod schemas into one module per schema and mark the package side-effect free, so consumers bundle only the schemas they import.

- Publish pending client changes from the next validated develop commit, even when CI was cancelled on the push that introduced them.

- Generate TypeScript types and Zod schemas from grow’s OpenAPI contract.
- Preserve future response enum strings so older clients can display a fallback.

## [0.0.0]

- Establish the release-policy baseline for the package.
