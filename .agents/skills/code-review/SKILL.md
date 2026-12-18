---
name: code-review
description: Repository-specific context for reviewing pull requests in grow-the-music-tree-api, the reference genre/tag/tree service for grow-the-music-tree-frontend.
license: MIT
---

`grow-the-music-tree-api` is a deployable Django/DRF service (uv, PEP 621), the Django app label is `grow` (not `api`) — flag any new code that assumes `api` as the label (e.g. in `apps.get_model()` calls or migration app references). It owns what used to be `hear-the-music-tree-api`'s `reference/*` namespace: a single-tenant, read-mostly canonical genre/tag/tree dataset. There is no per-user scoping and no "system user" concept here — that trick existed only in hear-api to fake single-tenancy inside a multi-tenant service.

## Scope boundary

This repo depends on two shared packages and must not reimplement what they already provide:
- `the-music-tree-api-kit` — generic, non-genre HTTP infra (`BaseModel`, `PrivateModel`, `AppModelViewSet`, `AppFilterSet`, `ErrorResponse`, pagination, etc.).
- `the-music-tree-genre-kit` — genre/tag/criteria/tree domain logic (`AbstractCriteria`, `AbstractCriteriaManager`, `GenreManager`/`TagManager`, criteria serializers).

Flag any PR that:
- Reimplements a class that already exists in one of these packages instead of importing/subclassing it.
- Adds new generic (non-genre) infra directly in `grow/` instead of proposing it for api-kit.
- Adds new genre/tag/criteria/tree logic directly in `grow/` instead of proposing it for genre-kit — this repo's own model code should be thin concrete subclasses (`Criteria(AbstractCriteria)`, `Genre`/`Tag` proxies) plus hook overrides for its own playlist-maintenance needs, not fresh tree-structure logic.
- Domain code that is genuinely local to grow only (artist/album/playlist/manual-playlist/play/song — deliberately *not* shared with hear-api) is expected and fine here.

## Config / fail-fast pattern

`grow/settings.py` reads `SECRET_KEY`/`DATABASE_URL` via `os.environ[...]` with no defaults — this is intentional fail-fast behavior, not an oversight. Don't suggest adding fallback defaults for these two required env vars. `DEBUG`/`ALLOWED_HOSTS` deliberately do use `os.environ.get(...)` with defaults (`"false"`/empty) since they're optional in local/dev setups — don't flag those as violating the fail-fast pattern.

## Migrations

Read `.agents/rules/migrations.md` before reviewing migration changes. Check model changes have matching migrations and validate MTI database/state behavior; hand-authored operations may be necessary.

## Dependency pins

The API Kit and the Genre Kit are uv workspace members under `packages/`, edited in this repo, so they have no Git pin to bump. `the-music-tree-genre-graph` (a genre-kit dependency) is pinned by version from PyPI in `uv.lock`. When reviewing a change to its version, confirm the release exists on PyPI and that `uv.lock` was regenerated in the same commit; a stale lockfile is easy to miss in review.

## Perf routing

A PR that adds a path to `SKIP_FILES`, `SKIP_SUFFIXES` or `SKIP_PREFIXES` in `scripts/perf_route.py` must show that `perf/`, `scripts/perf_ab.sh` and what they import don't read that path. Otherwise flag it: that PR's own `Perf run` would be skipped. New workflows and top-level paths run Perf in full until someone lists them, which is the intended safe default and not something to flag.

## Style and tooling

- Ruff config is vendored from `hear-the-music-tree-api/baselines/ruff.toml` (`line-length = 120`) via `extend` in `pyproject.toml` — don't suggest reformatting to a different line length or diverging from the vendored baseline.
- `mypy` runs with several error codes disabled repo-wide because of Django's dynamic model/manager typing (see `[tool.mypy] disable_error_code`) — don't ask for stricter local `# type: ignore` cleanup that fights this.
- No `print()`/debug leftovers.
