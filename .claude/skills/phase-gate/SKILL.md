---
name: phase-gate
description: Run and record a Gatehouse phase gate. Use when a phase or addendum slice (P0 to P6, PA, PB1 to PB4) says it is done, before committing it. Covers the clean-container run, the test run, reconcile.sql, the log scan, the commit and push, and the harness-log entry.
---

# Phase gate

> Written at the end of the build to codify the workflow used during it. It was not available while the phases were being built.

A phase is done only when its gate passes against the real container, not when the code compiles (CLAUDE.md rule 10). This is the sequence used for every gate entry in `harness/harness-log.md`.

## 1. Before you start the gate

- Confirm the phase's matrix rows in `docs/PLAN.md` section 8 have tests, and that decisions for every judgment call are already in `DECISIONS.md` (CLAUDE.md rule 11: same commit).
- Do not weaken a test to make it pass. If a test fails, fix the app. Change a test only when it contradicts the spec, and log why (CLAUDE.md workflow).

## 2. Run the gate

Run these in order from the repo root. Record the time you start and the time the suite finishes.

```bash
docker compose down -v && docker compose up -d --build
curl -s localhost:8080/api/health
BASE_URL=http://localhost:8080 pytest tests -q -x
docker compose exec -T db psql -U gatehouse -d gatehouse < scripts/reconcile.sql
docker compose logs app
```

Pass criteria:

1. The stack is healthy from a clean start (the spec limit is 60 s; the logged gates record 2 to 8 s).
2. The full suite passes. Docker-only tests (`test_restart_persists`, `test_env_override`, `test_exactly_once_restart`) are skipped unless `GATEHOUSE_DOCKER_TESTS=1`; run them as a separate pass when the phase touches restart, env or webhooks. Webhook receiver tests need `WEBHOOK_ALLOWED_HOSTS=host.docker.internal`.
3. `scripts/reconcile.sql` returns **zero rows**. Run it after every concurrency test too, and on the final database.
4. `docker compose logs app` has no errors, no 500s and no secrets (passwords, tokens, card numbers, webhook secrets, ticket codes, callback URLs with credentials). Check generated credentials without printing them.

If the gate fails, fix the app, rebuild, and run the whole gate again. A partial rerun does not count.

## 3. Commit and push

Only after the gate passes: commit, push, then log (CLAUDE.md workflow). Message format:

```
P2: orders core, gate green
```

Use the phase id and a short name (`PA: teams (Addendum A), gate green`, `PB3: transfers, gate green`). Review fixes use the `review:` prefix (`review: fix P0 findings`).

## 4. Append the harness-log entry

Append to `harness/harness-log.md` after the push. Never edit earlier entries; keep both histories on a merge.

- **Gates table row:** phase, gate time, clean start time, passed and skipped counts, new test ids, concurrency results with their numbers, reconcile result (zero rows), log scan result, bugs the tests caught (or "tests passed on first run").
- **Bugs table:** one row per bug caught before submission: time, who caught it (tests, security-reviewer, Codex, reconcile, load), the bug, the fix.
- **Human overrides:** one row each time the human overruled the AI: time, what the AI proposed, what was decided, why.
- If an addendum was involved, update the Addenda table (arrival, finish, minutes, tests added).
- A follow-up docs commit may correct a measured number (for example "docs: use measured PB4 gate timing").

## 5. Hand-offs

- After a gate, run the `cross-model-review` skill if the phase has not been reviewed.
- When a phase was built on another branch (P4 on `p4-edge`), merge, rebuild, and run the whole gate on the merged tree. Both branches' histories (serializers, decisions, plan, log) stay; protected modules stay as they were on the branch that owns them.

## What not to do

- Do not run a gate against a dirty database; `down -v` first.
- Do not call a phase green from a subset of tests.
- Do not record a number you did not measure; write "not measured".
