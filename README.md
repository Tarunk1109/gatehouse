# Gatehouse

[![CI](https://github.com/Tarunk1109/gatehouse/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/Tarunk1109/gatehouse/actions/workflows/ci.yml)

Built by Tarun Karnati (github.com/Tarunk1109)

The backend API for a multi-tenant event ticketing platform. Organizations create events and sell tickets, attendees buy them, and staff check people in at the door. There is no frontend: the API is the product. It was built in one day for the Harness Hackathon (Dec 5, 2026) against [`docs/SPEC.md`](docs/SPEC.md) and two addenda.

Python 3.12, FastAPI as a thin router (handlers take the raw `Request`), SQLAlchemy Core with parameterized SQL, Postgres 16, argon2id passwords, four uvicorn workers.

## Quickstart

```bash
docker compose up -d --build
curl -s localhost:8080/api/health
# {"status":"ok"}

curl -s -X POST localhost:8080/api/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"owner@example.com","password":"a-long-passphrase","name":"Owner"}'
# 201 {"user": {...}, "token": "..."}
```

Use the token as `Authorization: Bearer <token>`. Reset to a clean state with `docker compose down -v && docker compose up -d --build`. No other setup is needed: the compose file generates the database password and the cursor-signing secret on first start.

| Variable | Default | Meaning |
|---|---|---|
| `ORDER_HOLD_SECONDS` | `600` | How long a pending order holds inventory |
| `WEBHOOK_RETRY_BASE_SECONDS` | `2` | Base delay for webhook retry backoff |
| `WEBHOOK_ALLOWED_HOSTS` | empty | Comma-separated hostnames exempt from the private-address block |
| `APP_PORT` | `8080` | Published host port |
| `WEB_CONCURRENCY` | `4` | uvicorn workers |
| `ENABLE_DOCS` | `0` | Serve the FastAPI docs routes (off by default) |

## Features

**Core** ([`docs/SPEC.md`](docs/SPEC.md))

- Users, bearer-token sessions, organizations with owner and staff roles; every cross-tenant id is a 404.
- Events, ticket types, a public catalogue, sales windows, per-order limits.
- Orders with idempotency keys, a timed hold on inventory, pay, cancel and expiry. Overselling is prevented under concurrency.
- An append-only ledger and refunds; event cancellation; a waitlist that promotes when inventory frees up.
- Check-in by ticket code, attendee lists and CSV export (formula-safe), CSV import, event cover images.
- Signed webhooks with an outbox, retries with backoff, and SSRF protection.
- Cursor pagination on every list.

**Addendum A: teams** ([`docs/addenda/A.md`](docs/addenda/A.md)): a team tree inside an org (at most 5 deep, no cycles), team membership and leads, and team-scoped visibility of events, orders, tickets, the ledger and webhooks. Invisible is 404; visible but not allowed is 403.

**Addendum B** ([`docs/addenda/B.md`](docs/addenda/B.md)): service fees and tax; promo codes with redemption limits; ticket transfers (up to 3 per ticket, new code each time); reserved seating with seat maps and immutable labels.

57 routes in all; the index is in [`docs/API.md`](docs/API.md).

## Documentation

| Doc | What is in it |
|---|---|
| [`docs/SPEC.md`](docs/SPEC.md) and [`docs/addenda/`](docs/addenda/) ([A](docs/addenda/A.md), [B](docs/addenda/B.md)) | The scored spec |
| [`docs/PLAN.md`](docs/PLAN.md), [`docs/plans/PA.md`](docs/plans/PA.md), [`docs/plans/PB.md`](docs/plans/PB.md) | The build plan, traceability matrix (176 rows) and addendum plans |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Modules, ER and component diagrams, request pipeline, lock order, sequence diagrams, state machines, webhooks, team visibility |
| [`docs/API.md`](docs/API.md) | Endpoint index: method, path, caller, success code, error codes |
| [`docs/SECURITY.md`](docs/SECURITY.md) | Threat model with the file and test behind each defense |
| [`docs/TESTING.md`](docs/TESTING.md) | Test strategy, how to run, concurrency tests, `reconcile.sql` invariants, traceability counts |
| [`HARNESS.md`](HARNESS.md) | The engineering report: agents, roles, timeline, gates, bugs, overrides, lessons |
| [`DECISIONS.md`](DECISIONS.md) | Every judgment call where the spec was silent, with a table of contents |
| [`harness/harness-log.md`](harness/harness-log.md), [`harness/review-findings.md`](harness/review-findings.md) | Gate log and review findings |
| [`CLAUDE.md`](CLAUDE.md), [`AGENTS.md`](AGENTS.md) | Builder and reviewer rules |
| [`scripts/reconcile.sql`](scripts/reconcile.sql) | 30 ledger, inventory and ownership invariants; zero rows means healthy |
| [`.claude/skills/`](.claude/skills/), [`.claude/agents/`](.claude/agents/) | Harness skills (`phase-gate`, `addendum-intake`, `cross-model-review`) and subagents |

## Running the tests

The tests are black-box: they talk HTTP to the running container.

```bash
docker compose up -d --build
pip install -r requirements-dev.txt
BASE_URL=http://localhost:8080 pytest tests -q -x
docker compose exec -T db psql -U gatehouse -d gatehouse < scripts/reconcile.sql   # must print zero rows
```

Five tests restart or recreate containers and are skipped unless `GATEHOUSE_DOCKER_TESTS=1`. The webhook receiver tests need the stack started with `WEBHOOK_ALLOWED_HOSTS=host.docker.internal`. Set `GATEHOUSE_DOCS_ENABLED=1/0` to match the server for the direct schema checks. Details: [`docs/TESTING.md`](docs/TESTING.md).

## Continuous integration

Every push runs [CI](https://github.com/Tarunk1109/gatehouse/actions/workflows/ci.yml):
gitleaks over git history, Semgrep on `app/`, then a fresh Compose build, a
60-second health readiness check, `pytest tests -q` and `scripts/reconcile.sql`.
The runner sets `BASE_URL=http://localhost:8080`,
`WEBHOOK_ALLOWED_HOSTS=host.docker.internal` and enables the Docker lifecycle
tests. The full suite includes concurrency tests; there is no concurrency exclusion.
Docs are enabled for the main run; the opposite-mode direct check skips, while
the lifecycle test checks both configurations.

Each run uploads `harness-results` with scanner results, pytest JUnit XML,
reconciliation output (required to be empty) and a generated traceability report.
The [committed report](docs/TRACEABILITY.md) is a snapshot of the run identified
inside it, not a claim about unexecuted tests. Regenerate it from downloaded XML:

```bash
python3 scripts/traceability.py --junit /path/to/pytest.xml --source "run URL and commit"
```

Claude Code's edit-protection and fast Stop-test hooks are documented in
[HARNESS.md, enforced guides](HARNESS.md#enforced-guides).

## Test summary

Historical merge gate (P4 and Addendum B, 15:51, harness log):

| | |
|---|---|
| Full suite | **285 passed, 3 Docker-only skipped, 225.80 s** |
| `scripts/reconcile.sql` | zero rows |
| App logs | 25 lines, no errors, 500s or secrets |
| Test functions | 235 in 37 files (parametrized cases bring the run to 288) |
| Traceability | 176 matrix rows; 156 have a test of the exact planned name, 15 are covered under different names, 5 (all P5) have no test |

A later final review of `e0409bf` ran the suite with Docker tests enabled and recorded 287 passed and 1 failed (a test-isolation issue; it passed on its own). See [`docs/TESTING.md`](docs/TESTING.md).

P5 measurements: **25,240 load requests, 0 errors; all seven p95s below 500 ms
(worst 327.86 ms)**. Schemathesis: **6,956 generated cases passed, 0 server
errors**, across a 57-operation run and an additional 46-operation
authenticated run. Semgrep: **290 rules / 73 app files / 0 findings**.
Gitleaks: **18 non-merge commits / 0 findings**. Commands, raw results and
coverage limits: [`harness/measurements/`](harness/measurements/).

Current test inventory: **267 functions in 44 files; 352 collected cases**.
Traceability: **174/176 rules map to tests (159 exact names, 15 aliases)**;
the remaining **2/176** map to the measured load script and gitleaks.
Final gate (after the contract audit fixes, 18:16 EST): clean `down -v` rebuild,
**351 passed, 1 mode-specific skip in 397.68 s**, with all five Docker lifecycle
checks enabled (the skip is the docs-enabled-only check; the stack ran with
docs off). `reconcile.sql` returned **zero rows**; app logs had **14 lines,
0 errors, 0 matches** for the generated DB password, cursor secret, both mock
card numbers and the test password. The earlier P5 regression was 302 passed,
1 skip in 366.81 s.

## Known limitations

- **Local performance scope.** At 50 clients for 60 seconds, all seven route p95s were under 500 ms (worst: order creation, 327.86 ms; 25,240 requests, zero errors). This is a local mixed workload, not a production capacity guarantee. Raw results: [`harness/measurements/load.json`](harness/measurements/load.json).
- **Review history.** Two final review rounds, both fully fixed: **11 findings from Astra** (review of `e0409bf`: 6 medium, 5 low) and **6 findings from Fable** (transfers, promos, seats and webhooks: 1 medium, 5 low), each with a regression test. No critical or high findings were recorded; 0 remain open. See [`harness/review-findings.md`](harness/review-findings.md).
- A `GET` on an order can show `pending` for up to about a second after its hold expires, until the sweeper runs (decision 49).
- Webhook secrets are stored in plaintext, because HMAC signing needs them. Delivery is at least once, with no ordering guarantee. A webhook host that does not resolve at registration is 400, unless it is in `WEBHOOK_ALLOWED_HOSTS` (decision 141).
- Pagination cursors are signed with a generated secret, so they stop working after `docker compose down -v`.
- P4 and PB4 were built and reviewed by the same model (Codex). P5 added a separate read-only `security-reviewer` pass over the measurement/schema changes (0 new findings); this does not retroactively establish cross-model review of the original build.
- `docs/plans/pb4-draft/` is untracked scratch left from the PB4 draft and is not part of the documentation.
