# Memory of place changesets

Opt-in benchmark of `/v1/reference/changesets/` on a synthetic region edition (45,008 places by default). It builds the real `Dockerfile`, starts the API with its own start scripts (two workers) next to a disposable PostgreSQL 16 and Redis, caps the API container's memory and swap, and reads cgroup v2 counters. It needs Docker and a few GiB of free disk, and runs neither in CI nor in `pytest` (only its verdict has a unit test).

```bash
uv run python benchmarks/reference_memory/run.py
```

| option | default | |
|---|---|---|
| `--cap` | `384m` | The `gtmt-api` limit of staging and production (infrastructure `ansible/playbooks/group_vars/all.yml`). Check it before reading results. |
| `--places` | `45008` | Size of the seeded edition. |
| `--repeat` | `3` | Runs of each scenario, each in a fresh container on a fresh copy of the database. |
| `--scenarios` | all | Names from `scenarios()` in `run.py`. |
| `--image` | build one | Measure an already built image. |
| `--output` | `.agent-tmp/reference_memory` | Results JSON, `partial.json` while running, and the API log of each failed run. |

A run fails on an unexpected response, a `memory.events` OOM increase, a replaced gunicorn process, a stopped container, a missing metric or a publication that did not persist as expected. The command then exits with status 1.

`startup peak` is `memory.peak` before the operation, `warm` is `memory.current` after warming both workers, `peak (current)` and `peak (anon)` are the maxima sampled every 20 ms during the operation.

The synthetic places are leaf copies of the contract fixture's places. Their labels are mostly ASCII: a reference with many non-Latin labels needs more memory once decoded.
