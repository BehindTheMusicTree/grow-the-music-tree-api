#!/usr/bin/env bash
# Single validation entry point: CI runs this same script.
# Usage: scripts/check.sh [lint|test] (no argument runs both).
set -euo pipefail
target="${1-}"
if [ $# -gt 1 ] || { [ $# -eq 1 ] && [ "$target" != lint ] && [ "$target" != test ]; }; then
  echo 'usage: scripts/check.sh [lint|test]' >&2
  exit 2
fi
cd "$(dirname "$0")/.."
command -v uv >/dev/null || { echo 'uv is required: https://docs.astral.sh/uv/' >&2; exit 1; }
[ -f uv.lock ] || { echo 'uv.lock is missing: run `uv lock` and commit it' >&2; exit 1; }
uv sync --frozen --all-extras
if [ "$target" != test ]; then
  uv run --frozen python -c 'import pre_commit' || { echo 'check failed: if the error above is ModuleNotFoundError, add pre-commit to [dependency-groups] dev' >&2; exit 1; }
  uv run --frozen python -m pre_commit run --all-files
fi
# genre-kit reads its database from POSTGRES_TEST_* instead of testcontainers,
# so this starts a throwaway PostgreSQL 16 and removes it on exit.
run_genre_kit_tests() {
  local cid port i
  cid=$(docker run -d --rm -e POSTGRES_USER=graph_test -e POSTGRES_PASSWORD=graph_test -e POSTGRES_DB=graph_test -e POSTGRES_HOST_AUTH_METHOD=trust -p 127.0.0.1::5432 postgres:16-alpine ${TEST_PG_NO_DURABILITY:+-c fsync=off -c synchronous_commit=off -c full_page_writes=off})
  trap "docker rm -f '$cid' >/dev/null 2>&1 || true" EXIT
  for i in $(seq 1 60); do
    docker exec "$cid" pg_isready -h 127.0.0.1 -U graph_test >/dev/null 2>&1 && break
    [ "$i" -lt 60 ] || { echo 'genre-kit: PostgreSQL did not become ready' >&2; exit 1; }
    sleep 1
  done
  port=$(docker port "$cid" 5432 | awk -F: 'NR==1 {print $NF}')
  (
    unset PYTEST_ADDOPTS
    cd packages/genre-kit
    POSTGRES_TEST_DATABASE=graph_test POSTGRES_TEST_USER=graph_test POSTGRES_TEST_HOST=127.0.0.1 POSTGRES_TEST_PORT="$port" \
      uv run --frozen python -P -m pytest -q -p no:cacheprovider --no-cov --import-mode=importlib -o django_find_project=false
  )
}

if [ "$target" != lint ]; then
  # -P keeps the working directory off sys.path, so a broken install is not hidden.
  uv run --frozen python -P -m pytest
  # Each kit's `tests` package would collide with Grow's, so each suite gets its own process.
  # CI sets PYTEST_ADDOPTS=-n auto for Grow's suite; the kit suites run serially, one database each.
  (
    unset PYTEST_ADDOPTS
    cd packages/api-kit
    uv run --frozen python -P -m pytest -q -p no:cacheprovider --no-cov -o django_find_project=false
  )
  run_genre_kit_tests
fi
