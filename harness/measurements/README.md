# P5 measurement artifacts

Baseline: `master` at `71cd8e1`, followed by the docs-only OpenAPI repair in
this commit. Measurements use the real Docker Compose app on port 8080.

Environment: Apple M4, 32 GiB host RAM; Docker aarch64 VM with 10 CPUs and
8,321,515,520 bytes RAM; Postgres 16; Python 3.12; four uvicorn workers.
Host tooling uses Python 3.12.12, httpx 0.28.1 and pytest 8.3.4.

## Reproduce

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements-dev.txt
ENABLE_DOCS=1 WEBHOOK_ALLOWED_HOSTS=host.docker.internal docker compose up -d --build
.venv/bin/python scripts/seed_perf.py --manifest /tmp/gatehouse-perf-p5.json
.venv/bin/python scripts/load.py --manifest /tmp/gatehouse-perf-p5.json \
  --clients 50 --duration 60 --list-limit 0 --output harness/measurements/load.json
uvx --python 3.12 schemathesis run http://localhost:8080/openapi.json --checks not_a_server_error
uvx --python 3.12 semgrep --config auto app/ --json --output harness/measurements/semgrep.json
gitleaks detect --source . --log-opts='--all' --redact --report-format json \
  --report-path harness/measurements/gitleaks.json
```

The seed manifest contains a live bearer token, is mode 0600, and must stay
outside the repository. Seeding refuses to overwrite an existing manifest;
use a fresh path for a fresh org. No live credentials are in these artifacts.
The seeder verifies all four counts by walking API pages: exactly 100 events,
5,000 paid orders, 10,000 tickets and 5,000 ledger entries; gross/net 10,000,000
cents and refunded 0. Independent database counts and reconciliation are
recorded in the harness log.

`load.json` records per-route sample counts, status counts, errors, cursor
requests and nearest-rank p50/p95/p99/max. Fifty closed-loop clients maintain
one in-flight request each, with equal round-robin route admissions, no think
time, a five-second warmup, a sixty-second admission window and full drain.
List requests omit `limit` (server default 50); public lists filter to the
seeded org. Resource IDs vary across the seed and lists follow issued cursors.
Every write creates a fresh positive-price quantity-one pending order, not
an idempotency replay. Preflight/warmup writes are excluded from timing.
This is a local mixed-workload measurement, not an open-loop capacity test
or fifty clients dedicated to each route simultaneously.

`fuzz-initial.txt` preserves the failed baseline invocations; an empty schema
is not counted as a pass. `fuzz.txt` / `fuzz-authenticated.txt` retain the first
successful schema runs. The final reruns after the required-header metadata
correction are `fuzz-final.txt` (**3,570 passing cases / 57 operations**) and
`fuzz-authenticated-final.txt` (**3,386 / 46**), **zero server errors**.
The supplementary authenticated run used a fresh org and fixed live path IDs;
DELETE/cancel/logout and unseeded ticket/webhook-ID routes were excluded.
Its remaining warnings and the public run's auth/missing-data warnings are
preserved, not treated as exhaustive service coverage.

`suite-baseline.txt` records the owner-race synchronization failure.
`suite-final.txt` records **302 passed, 1 docs-mode-only skipped in 366.81 s**,
with all five Docker lifecycle cases enabled on the fresh isolated
`gatehouse-p5-gate` project at port 8082. The complementary disabled-docs case
passed separately in **0.07 s**, and all documentation URLs were checked
disabled on the main stack afterward. Both DBs reconciled to zero rows;
the temporary gate project and its volumes were removed afterward, without
removing the main perf dataset or pre-existing P4 stack.

Scan details and limits are in `scanner-results.md`.
No finding baselines or suppressions were introduced.
