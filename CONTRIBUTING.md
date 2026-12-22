# Contributing Guidelines

Thank you for your interest in contributing! This project is currently maintained by a solo developer, but contributions, suggestions, and improvements are welcome.

## Table of Contents

- [Contributors vs Maintainers](#contributors-vs-maintainers)
- [Development Workflow](#development-workflow)
  - [1. Environment Setup](#1-environment-setup)
  - [2. Branching](#2-branching)
  - [3. Testing](#3-testing)
  - [4. Committing](#4-committing)
  - [5. Pull Request Process](#5-pull-request-process)
- [License & Attribution](#license--attribution)

## Contributors vs Maintainers

**Contributors** can submit bug reports and feature requests via GitHub Issues, propose changes via Pull Requests, improve documentation, and participate in discussions.

**Maintainers** review and merge Pull Requests, manage repository configuration, and are responsible for project direction.

**Important:** No direct commits to `main` or `develop` — all changes, including from maintainers, go through Pull Requests.

Currently this project has a solo maintainer, but the role may expand as the project grows.

## Development Workflow

### 1. Environment Setup

#### Prerequisites

- Python 3.14
- [uv](https://docs.astral.sh/uv/)
- Docker + Docker Compose (for Postgres, or to run the full stack containerized)

#### Installation

```bash
git clone https://github.com/BehindTheMusicTree/grow-the-music-tree-api.git
cd grow-the-music-tree-api
docker compose up
```

This starts Postgres and the API with dev-friendly defaults already set in `docker-compose.yml` — no env file needed. See [README.md](README.md) for the local (uv + external Postgres) alternative and the full environment variable reference.

### 2. Branching

- **`main`** — production. Coolify auto-deploys to prod on every push. No direct commits — only merges from PRs.
- **`develop`** — staging integration branch. Coolify auto-deploys to staging on every push. No direct commits — only merges from PRs.
- **`feature/<name>`** — all develop-targeted work (new features, non-urgent fixes, maintenance/tooling), branched from `develop`, merged back into `develop` via PR.
- **`release/<name>`** — cuts a release from `develop`, merged into both `main` and back into `develop` via PR.
- **`hotfix/<name>`** — urgent production fixes, branched from `main`, merged into both `main` and `develop` via PR.

There is no automated branch-name enforcement (no `branch-protection.yml` workflow) — these prefixes are a convention, not a CI-checked rule.

### 3. Testing

```bash
uv run pytest
```

Tests run against PostgreSQL 16, started in Docker by testcontainers, so Docker must be running; no environment variables are needed. The migration check is also a test (`tests/integration/test_migrations.py`). Also run before opening a PR:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy grow packages/grow-contracts/src
uv run django-admin makemigrations grow --check --dry-run
```

The latency SLO suite (README, "Performance") runs in CI (required gate `Perf` over job `Perf run`, gates auto-merge; `Perf run` is skipped and the gate passes when a PR only touches non-runtime files, see README "Performance"); don't run it locally before a PR. Run it locally only to debug a red `Perf` or to test a change not meant to merge.

These are the same checks CI runs (`.github/workflows/ci.yml`, jobs `lint / check`, `api-schema`, `pytest / check`) on every PR to `main` or `develop`.

### 4. Committing

Structured commit format inspired by [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/):

```
<type>(<scope>): <summary>
```

Types: `feat`, `fix`, `refactor`, `docs`, `chore`, `test`, `style`, `perf`, `ci`.

Examples:

- `feat(track): add batch upload endpoint`
- `fix(genre): handle empty genre nodes`
- `chore: update dependencies`

Use imperative mood, keep the summary under ~70 characters, include issue IDs when applicable.

### 5. Pull Request Process

Before opening a PR:

- ✅ `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy grow packages/grow-contracts/src`, and `uv run pytest` all pass
- ✅ Latency SLOs: checked by CI job `Perf`, not locally
- ✅ New features/bug fixes have corresponding tests
- ✅ `CHANGELOG.md` updated under `[Unreleased]`
- ✅ `README.md` updated if endpoints, env vars, or setup steps changed
- ✅ No secrets, large files, or accidental commits
- ✅ Branch targets `develop` (`feature/*`) or `main` (`release/*`, `hotfix/*`)

**PR title** follows the same `<type>(<scope>): <summary>` format as commits, e.g. `feat(track): add batch upload endpoint`.

### Breaking API changes

Clients may run against a newer API than the one they were built for, so `openapi.yaml` stays compatible with
the last release. The `api-schema` CI job compares it with the `openapi.yaml` of the highest `vX.Y.Z` tag
(`scripts/openapi_breaking.py`, [oasdiff](https://github.com/oasdiff/oasdiff)). Breaking changes are oasdiff's
errors plus `CHECKS_RAISED_TO_ERROR` in that script, minus `CHECKS_LOWERED_TO_WARNING`: removing a route, parameter
or field (deprecated or not) and changing a `pattern`, among others.

A new response field or a new value in a response enum is not breaking: clients must ignore the fields and accept the
string values they do not know, as `@behindthemusictree/grow-api` does. The check does not cover two consumers that
reject such additions, so coordinate them by hand:

- **Curation export:** the pipelines validate it against the closed `curation_export` schema of
  `the-music-tree-grow-contracts`. Release the package and update the pipelines' pin along with the API change.
- **Numeric enums** (the genre graph's `contractVersion`): the client validates them strictly.

To ship an intentional break:

1. Deprecate first: mark the old route or field deprecated, ship its replacement and release both.
2. Remove it in a major release: `apiVersion` in `.github/api-client-release-plan.json` must have a higher major
   than the last tag, with its `reason`. The check then reports the breaks and passes.
3. Coordinate that release with every client, so that none reaches an API that dropped what it still uses.

CI enforces the planned major, not the earlier deprecation. To run the check locally, with oasdiff installed and
tags fetched: `python3 scripts/openapi_breaking.py`.

### Release tags

Prepare the stable version in `pyproject.toml` and a matching nonempty dated
`CHANGELOG.md` section on the release or hotfix branch. After the PR merges to
`main`, the shared release workflow creates the immutable `vX.Y.Z` tag; do not
create, move, or delete it manually. The workflow creates no GitHub Release or
package. Deployments continue to follow pushes to `develop` and `main`.

Before the first automated release, provision the release App and tag protections
using the organization release-automation procedure, and promote this policy to
`main` in a separate PR without a version change. The initial policy activation
never creates a tag, including if a version bump is combined with it. Promoting to
`main` deploys production and requires separate authorization.

## License & Attribution

All contributions are made under the project's Apache License 2.0. You retain authorship of your code; the project retains redistribution rights under the same license. See the [LICENSE](LICENSE) file for details.
