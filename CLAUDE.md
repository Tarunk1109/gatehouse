# Gatehouse: builder rules (Claude Code)

Source of truth: `docs/SPEC.md` plus every file in `docs/addenda/`. Build plan: `docs/PLAN.md`.
If the plan and the spec disagree, the spec wins. Log the conflict in `DECISIONS.md`.

## Role
You are the builder. Codex is the independent reviewer (see `AGENTS.md`).
Tests in `tests/` are written by the `test-writer` subagent from the spec, never from app code.
Security review is done by the `security-reviewer` subagent and by Codex Security.

## Commands
- Start: `docker compose up -d --build`
- Clean reset: `docker compose down -v && docker compose up -d --build`
- Health: `curl -s localhost:8080/api/health`
- Tests (host, against the running container): `BASE_URL=http://localhost:8080 pytest tests -q -x`
- Ledger and inventory check (must return zero rows): `docker compose exec -T db psql -U gatehouse -d gatehouse < scripts/reconcile.sql`
- Logs (check for secrets): `docker compose logs app`

## Non-negotiables
1. Every handler runs in this order: auth (401) > load parent-scoped resources (404) > role check (403) > parse and validate (413, 400) > service (409, 402 last).
2. Handlers take the raw `Request`. No Pydantic body params, no `Depends` validation, path ids are `str`.
3. SQL is parameterized `text()` only. Never build SQL with f-strings or concatenation.
4. Inventory counters change only in `app/inventory/service.py`. The ledger is written only through `ledger.append`. Webhooks are created only through `emit()`. Response shapes live only in `app/serializers.py`.
5. Lock order: idempotency key > org > event > orders (id asc) > tickets > ticket types (id asc) > waitlist > inserts. Use `FOR NO KEY UPDATE`. Use DB `now()` for every state decision, never the Python clock. Team tree and team membership changes take the org row `FOR NO KEY UPDATE`; writes that set an event's `team_id` take it `FOR SHARE`.
6. Another tenant's resource is always 404, never 403. Every nested lookup is scoped by its parent (`WHERE id = :id AND org_id = :org`).
7. Never log request bodies, headers, tokens, passwords, card numbers or webhook secrets. Error messages never echo user input.
8. Every non-2xx body is `{"error": {"code": ..., "message": ...}}`, with codes only from `app/core/errors.py`.
9. Timestamps out: `YYYY-MM-DDTHH:MM:SSZ`. Money: integer cents.
10. A phase is done only when its gate passes against the real container, not when the code compiles.
11. Every judgment call goes into `DECISIONS.md` in the same commit.
12. No features, dependencies or abstractions beyond `docs/PLAN.md`.
13. Team visibility (Addendum A): every org route touching events, orders, tickets, the ledger or webhooks uses `app/core/visibility.py` (`load_access`, `load_event`, `load_org_order`, the `event_covered`/`event_led` SQL predicates). Invisible is 404, visible but not allowed is 403. See PLAN.md section 11.

## Plan amendments (these override docs/PLAN.md)
- **Pagination ordering:** add `seq bigserial` to every table that is listed, and paginate on `(scope, seq)` instead of `(created_at, id)`. Rows inserted in one transaction share `now()`, so `(created_at, id)` gives a random order within a batch (tickets from one order, CSV imports). The cursor encodes `seq`.
- **Login rate limit:** block only when MORE than 10 failures for that email are already recorded in the last 60 s (literal spec reading). After exactly 10 failures the right password still logs in and an 11th wrong attempt is 401; the next attempt is 429, even with the right password. Keep the per-email serialization. Record this in DECISIONS.md.
- **Pinned HTTPS webhook delivery:** connect to the validated IP, set the `Host` header to the hostname, and pass `extensions={"sni_hostname": hostname}` to httpx so TLS verifies against the real name.

## Workflow
- After each gate passes: commit, push, then append one entry to `harness/harness-log.md`.
- Commit message format: `P2: orders core, gate green`.
- When an addendum lands: save it to `docs/addenda/NN.md`, add its rules to the traceability matrix in `docs/PLAN.md`, and finish the current gate first unless it changes the runtime contract.
- If a test fails, fix the app, not the test. Only change a test if it contradicts the spec, and log why.

## What to log in harness/harness-log.md
- Gate pass times
- Bugs caught by tests, the security reviewer or Codex (one line each)
- Places where the human overruled the AI (one line each)
- Addendum arrival time, time to implement, and tests added
