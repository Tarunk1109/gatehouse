**Verdict:** your patterns are sound. The changes below matter most, because each one removes a class of hidden-test or security failures. Paste the rest into `PLAN.md` for Opus.

## 0. Changes to your decisions

| Your decision | Change | Why |
|---|---|---|
| FastAPI + Pydantic validation | Handlers take raw `Request` only. No Pydantic body params, no `Depends` validation, path IDs as `str`. Validate manually inside a fixed pipeline. | FastAPI rejects malformed JSON before auth runs, which breaks 401 > 404 > 403 > 400 > 409. |
| SQLAlchemy | Sync engine + psycopg3, explicit `text()` SQL, no ORM mapping. | The ORM identity map returns stale rows after `FOR UPDATE`, a classic oversell bug. |
| Alembic (implied) | Numbered SQL files plus a 30-line runner, run once in `entrypoint.sh` before uvicorn. | Faster, and an addendum becomes `002_*.sql`. |
| Conditional UPDATE for inventory | `SELECT ... FOR NO KEY UPDATE` on ticket type rows (id order) as the single mutex, with `sold_count`/`held_count` and `CHECK (sold_count + held_count <= quantity)`. | Waitlist-first release needs serialization anyway, and the CHECK makes overselling impossible even with a code bug. |
| Expiry on access + sweeper | Sweeper every 250 ms. Pay/cancel on a time-expired order expires it, commits, then returns 409. | The spec tolerates sweeper lag on reads but not on pay/cancel. |
| Outbox | Fan out at write time: one `webhook_deliveries` row per subscribed webhook, in the business transaction. | "Exactly one logical delivery" becomes atomic with the action. |
| In-process worker | Keep it, as a daemon thread in each of 4 uvicorn workers. All shared state lives in Postgres. | Login failures and delivery leases must be consistent across processes and restarts. |
| Password hash (unspecified) | argon2id (m=19 MiB, t=2, p=1). | bcrypt stops at 72 bytes and the spec allows 1,024 characters. As far as I know bcrypt 5 raises instead of truncating; confirm before relying on it. |
| Tokens (unspecified) | Opaque 32-byte tokens, SHA-256 stored in `sessions`. No JWT. | Logout needs revocation, and it removes the JWT attack class. |
| Email validation | Simple regex, not `EmailStr`. | I believe `email-validator` rejects reserved TLDs such as `.test`, which test suites often use. |
| Covers | Store as `bytea` in Postgres. | Persists with the volume, works across workers, and has no path traversal surface. |
| Tooling | Keep contract tests, concurrency tests, one Schemathesis run for 500s, Semgrep, gitleaks, Codex review. Drop ZAP and stateful Schemathesis. Hypothesis is optional. Use a 60-line httpx load script unless your Locust harness is prebuilt. | The cut tools earn the least in 6 hours. |

## 1. Structure and ownership

```
docker-compose.yml  Dockerfile  entrypoint.sh  requirements.txt (pinned, wheels only, incl. tzdata)
README.md  DECISIONS.md  HARNESS.md  CLAUDE.md  PLAN.md
migrations/001_init.sql            # full schema at P0; addenda = 002+
app/
  main.py          # app, fixed router list, exception handlers, lifespan starts worker thread
  settings.py      # env parsing only
  serializers.py   # the only place response shapes live; append-only
  core/
    http.py        # @route wrapper, Ctx, capped body read, JSON/multipart parse, page params
    errors.py      # ApiError + code registry
    db.py          # engine, session, deadlock retry
    migrate.py     # SQL runner under pg_advisory_lock
    authz.py       # authenticate, load_org_member, PERMISSIONS dict (action -> roles)
    security.py    # argon2, token and code generation, sha256
    pagination.py  timeutil.py  validation.py (strict base model, SafeStr)
  auth/ orgs/ events/ orders/ refunds/ ledger/ waitlist/ checkin/   # each: routes.py, service.py, schemas.py
  inventory/service.py   # ONLY code that writes sold_count/held_count: reserve, release, promote
  attendees/             # list/search, CSV import/export
  covers/
  webhooks/  routes.py  outbox.py (emit)  delivery.py  ssrf.py  signing.py
  worker/    loop.py (frozen)  sweeper.py
tests/  conftest.py  contract/  concurrency/  security/
scripts/ seed_perf.py  load.py  reconcile.sql
harness/  logs/
```

**Agents (max 3, git worktrees):**
- **A, core (serial):** `core/`, auth, orgs, events, inventory, orders, refunds, ledger, waitlist, checkin, `worker/sweeper.py`.
- **B, edge (starts after P1):** `webhooks/` (not the `emit` signature), `attendees/`, `covers/`.
- **C, tests:** `tests/` and `scripts/` only, written from the spec and the matrix. Never reads app code and never fixes it.

**Frozen after P0:** `migrations/001`, `core/*`, `main.py`, `worker/loop.py`. Only A touches them, and only at a gate.

**Frozen contracts:** `emit(db, org_id, type, data)`, `inventory.reserve/release/promote(db, tt_rows, ...)`, `ledger.append(db, ...)`, and the `Ctx` API.

## 2. Schema (`001_init.sql`)

All ids are `uuid DEFAULT gen_random_uuid()`. All tables have `created_at timestamptz NOT NULL DEFAULT now()`.

```sql
users(id PK, email text UNIQUE NOT NULL /* lowercased */, name text NOT NULL, password_hash text NOT NULL)
sessions(token_hash bytea PK, user_id FK users, expires_at timestamptz NOT NULL)
login_failures(id bigserial PK, email text NOT NULL)            -- idx (email, created_at)
organizations(id PK, name text NOT NULL, slug text UNIQUE NOT NULL)
memberships(org_id FK, user_id FK, role text CHECK (role IN ('owner','staff')), PK(org_id,user_id))
  -- idx (user_id, created_at, org_id)
events(id PK, org_id FK, title, description, timezone text, starts_at_local text, ends_at_local text,
  starts_at timestamptz, ends_at timestamptz, CHECK (ends_at > starts_at),
  status text DEFAULT 'draft' CHECK (status IN ('draft','published','cancelled')))
  -- idx (org_id, created_at, id); partial idx (created_at, id) WHERE status='published'
event_covers(event_id PK FK, content_type text CHECK (content_type IN ('image/png','image/jpeg')), data bytea NOT NULL)
ticket_types(id PK, event_id FK, org_id, name text,
  price_cents int CHECK (price_cents BETWEEN 0 AND 100000000),
  quantity int CHECK (quantity BETWEEN 1 AND 1000000),
  max_per_order int DEFAULT 10 CHECK (max_per_order BETWEEN 1 AND 1000),
  sales_start timestamptz, sales_end timestamptz,
  sold_count int NOT NULL DEFAULT 0 CHECK (sold_count >= 0),
  held_count int NOT NULL DEFAULT 0 CHECK (held_count >= 0),
  CHECK (sold_count + held_count <= quantity))                   -- idx (event_id, created_at, id)
orders(id PK, user_id FK, event_id FK, org_id, total_cents bigint CHECK (total_cents >= 0),
  status text CHECK (status IN ('pending','paid','cancelled','expired','partially_refunded','refunded')),
  expires_at timestamptz, paid_at timestamptz, card_last4 text, idempotency_key text,
  source text DEFAULT 'checkout' CHECK (source IN ('checkout','waitlist')))
  -- idx (user_id, created_at, id); (org_id, created_at, id); partial (expires_at) WHERE status='pending'
order_items(order_id FK, ticket_type_id FK, quantity int CHECK (quantity > 0), unit_price_cents int, PK(order_id, ticket_type_id))
tickets(id PK, org_id, event_id, ticket_type_id FK, order_id FK NULL /* NULL = comp */, refund_id uuid NULL,
  holder_email text, holder_name text, code text UNIQUE NOT NULL, price_cents int NOT NULL,
  status text CHECK (status IN ('valid','void','checked_in')), checked_in_at timestamptz)
  -- idx (event_id, created_at, id); (order_id); (holder_email, created_at, id)
idempotency_keys(user_id FK, key text, fingerprint text NOT NULL, response_status int, response_body jsonb, PK(user_id, key))
refunds(id PK, org_id, order_id FK, amount_cents bigint, ticket_ids uuid[], reason text CHECK (reason IN ('refund','event_cancelled')))
ledger_entries(id PK, org_id, order_id FK, refund_id uuid NULL, type text CHECK (type IN ('payment','refund')),
  amount_cents bigint CHECK (amount_cents >= 0))
  -- idx (org_id, created_at, id); idx (org_id, type) INCLUDE (amount_cents)
  -- UNIQUE (order_id) WHERE type='payment'      <- double payment impossible at DB level
  -- UNIQUE (refund_id) WHERE type='refund'
  -- trigger: RAISE EXCEPTION on UPDATE, DELETE, TRUNCATE
waitlist_entries(id PK, seq bigserial, ticket_type_id FK, user_id FK, UNIQUE(ticket_type_id, user_id))  -- idx (ticket_type_id, seq)
webhooks(id PK, org_id FK, url text, event_types text[], secret text)   -- idx (org_id, created_at, id)
webhook_deliveries(id PK, event_id uuid NOT NULL /* payload "id" */, webhook_id FK ON DELETE CASCADE, org_id,
  type text, payload jsonb, state text DEFAULT 'pending' CHECK (state IN ('pending','delivered','failed')),
  attempts int DEFAULT 0, next_attempt_at timestamptz DEFAULT now(), locked_until timestamptz,
  UNIQUE(event_id, webhook_id))                  -- partial idx (next_attempt_at) WHERE state='pending'
webhook_attempts(id PK, delivery_id FK ON DELETE CASCADE, webhook_id, status_code int NULL, error text)
  -- idx (webhook_id, created_at, id)
```

Every list uses keyset pagination on `(created_at, id)` with the scope column leading the index. The cursor is `base64url(json([iso_ts, uuid]))`, decoded strictly, and any decode failure is 400. The cursor encodes only a position; the tenant filter always comes from the auth context.

## 3. Build order (now 11:40, final commit 17:30)

Push after every gate. Send the submission email as soon as the repo is public, so only the final commit time is left at risk.

| Phase | Time | Scope | Gate (all must pass) |
|---|---|---|---|
| P0 Foundation | 11:40-12:20 | Compose, Dockerfile, entrypoint, migration runner, full schema, `core/*`, error handlers, health, auth, stub routers for every module, test fixtures | `down -v && up -d` healthy in under 60 s. `ORDER_HOLD_SECONDS=2 docker compose up` is visible inside the app. Malformed JSON, unknown route and a NUL byte all return an enveloped 4xx. Auth tests green. Data survives `restart`. |
| P1 Tenancy + catalogue | 12:20-13:05 | Orgs, members, events, DST, ticket types, public routes, pagination | Contract tests for sections A, O, E1-E16 green. Error-priority and cross-tenant matrices green for all routes so far. |
| P2 Orders core | 13:05-14:20 | Inventory, create order + idempotency, pay, cancel, sweeper, tickets, ledger append, order reads. `emit()` is called from day one. | 200 concurrent buyers on quantity 50 sell exactly 50. 20 concurrent pays give one 200 and one ledger row. 20 same-key creates give one order. `reconcile.sql` returns zero rows. |
| P3 Money + queue | 14:20-15:20 | Refunds, ledger endpoint, waitlist + promotion, event cancellation, check-in | A random concurrent buy/refund/cancel run keeps `reconcile.sql` at zero rows. 20 concurrent check-ins give one 200. Promotion tests green. |
| P4 Edge (agent B, parallel 13:05-15:20) | merge 15:20-15:35 | Webhook CRUD, delivery worker, SSRF, signing, attendees, CSV, covers | Receiver gets a signed payload with a stable id across retries. One logical delivery survives a restart mid-retry. SSRF list all 400. CSV and cover tests green. |
| P5 Hardening | 15:35-16:35 | Codex Security findings, Schemathesis `not_a_server_error`, perf seed + load, Semgrep, gitleaks, section 6 checklist | Zero 500s in fuzz. p95 under 500 ms at 50 clients on the seeded org. No high or critical findings open. No secrets in `docker compose logs`. |
| Addenda buffer | 16:35-17:05 | Addenda, or failing tests by score impact | Addendum tests green, full suite still green. |
| P6 Ship | 17:05-17:30 | README, DECISIONS, HARNESS, logs, fresh clone, `docker compose up`, full suite | Clean-clone run green. Repo public. Final commit pushed. |

When an addendum arrives, finish the current phase to its gate before reading it, unless it changes the runtime contract.

If you run serially with no agent B, do webhooks after P3 and cut every optional item in section 9.

## 4. Edge cases and exact handling

### 4.1 Request pipeline (fixes error priority everywhere)

Every route is `async def wrapper(request)`. It reads the raw body with a per-route cap, records oversize without raising, then calls `run_in_threadpool(handler, ctx)`. The handler always runs these steps in order:

1. `ctx.user()`: 401.
2. Load the org and membership, then every nested resource with a parent-scoped query (`WHERE id=:id AND org_id=:org`): 404. A malformed id in the path is 404.
3. `require(role, action)`: 403. This comes after the nested lookup, so staff cancelling a missing event gets 404.
4. `ctx.json(Model)`, query params, `Idempotency-Key`: 413 if oversize, else 400.
5. Service call: 409 (and 402 last, for pay).

Rules for the wrapper:
- Raising rolls back. Returning commits, including a returned error response, which is how "expire, commit, then 409" works.
- Retry the handler up to 3 times on deadlock or serialization failure.
- Set `lock_timeout=5s` and `statement_timeout=10s`.
- Set the threadpool limiter to 16 tokens and the pool to 16 + 4 per process, with Postgres `max_connections=150`. Threads then never wait on the pool.

Validation rules:
- Use `model_validate_json` with `strict=True, extra='forbid'`.
- `SafeStr` rejects NUL and unencodable surrogates. Both cause 500s in Postgres otherwise.
- Error messages use only `loc` and `msg` from Pydantic, never `input`, so passwords and card numbers are never echoed.
- Unique races use `INSERT ... ON CONFLICT DO NOTHING RETURNING`. No row means 409 (`email_taken`, `slug_taken`, `already_member`, `already_on_waitlist`), never a 500.

Order-specific permission: buyer proceeds, an org member who is not the buyer gets 403 on pay/cancel, everyone else gets 404.

### 4.2 Lock order and critical transactions

Global order: **idempotency key insert, then org, then event, then order (id asc), then tickets, then ticket types (id asc), then waitlist rows, then inserts.**

- Use `FOR NO KEY UPDATE` for all row mutexes, so foreign key inserts never block on them.
- Never wait on an order or ticket lock while holding a ticket type lock. Use `SKIP LOCKED` if you must.
- Every write that touches orders, tickets or inventory takes the event `FOR SHARE` first. Publish, event PATCH and cancel take it exclusively. This stops a promoted or newly created order from escaping a concurrent cancellation.
- Use DB `now()` for all state decisions, never the Python clock.

| Tx | Lock sequence | Notes |
|---|---|---|
| T1 create order | key insert, event S, ticket types X | Steps below |
| T2 pay | event S, order X, ticket types X | `held -= q, sold += q`, tickets, ledger, emit |
| T3 cancel order | event S, order X, ticket types X | Release, promote |
| T4 expire (sweeper) | event S, order X `SKIP LOCKED`, ticket types X | Re-check pending and expired after locking |
| T5 refund | key insert, event S, order X, tickets X, ticket types X | Void, release, promote, refund, ledger, emit |
| T6 cancel event | event X, orders X (id asc), ticket types X | Set-based SQL, one transaction |
| T7 check-in | event S, then one conditional UPDATE | `WHERE code=:c AND event_id=:e AND status='valid'` |
| T8 CSV import | event S, ticket types X | All-or-nothing capacity check |
| T9 ticket type PATCH | event S, ticket type X | `quantity_below_sold`; promote if quantity rose |
| T10 waitlist join/leave | event S, ticket type X | All waitlist mutations sit under the ticket type lock |
| T11 member change | org X | Count owners after locking |
| T12 webhook claim | delivery rows `SKIP LOCKED` | Lease, commit, HTTP, record |

Possible deadlocks and why they cannot occur:
- Multi-line orders on overlapping ticket types: sorted ids.
- Pay vs cancel event: cancel waits on the order, pay never waits on the event exclusively.
- Sweeper vs pay: `SKIP LOCKED`.
- Duplicate idempotency keys: the waiter holds nothing else.

**T1 steps:**
1. Auth, then the event must be published, else 404.
2. Shape-validate the header and body: 400.
3. Merge lines per ticket type. Fingerprint = `sha256("order|event_id|sorted merged lines")`.
4. SELECT the key row. Same fingerprint: replay the stored status and body. Different: remember the conflict.
5. Load ticket types unlocked. Any not in this event: 400 `validation_error`. Merged quantity over `max_per_order`: 400 `max_per_order_exceeded`.
6. Remembered conflict: 409 `idempotency_conflict`.
7. `INSERT idempotency_keys ... ON CONFLICT DO NOTHING RETURNING`. No row means a concurrent twin committed: re-SELECT, then replay or conflict.
8. Event `FOR SHARE`, re-check published.
9. Event started or outside any line's window: 409 `sales_closed`.
10. Lock ticket types in id order. Any quantity over `quantity - sold - held`: 409 `sold_out`.
11. Total above 0: `held += q`, pending order, `expires_at = now() + hold`. Total 0: `sold += q`, paid order, tickets, emit `order.paid`, no ledger entry.
12. Store the response snapshot on the key row, commit, return 201.

A failure rolls the key row back, so failed requests never consume a key.

**T2 steps:**
1. `card_number` is not one of the two known strings: 400 `invalid_card`.
2. Lock, then status is not pending: 409.
3. `expires_at <= now()`: expire inline, commit, return 409.
4. Decline card: 402, nothing written.
5. Otherwise pay. Store only `card_last4`.

**T6 steps (all set-based):**
1. Status to cancelled.
2. Delete the waitlist entries first, so nothing gets promoted.
3. Pending orders to cancelled.
4. Void every non-void ticket, with `RETURNING order_id, price_cents`.
5. Per order with an amount above 0: one `refunds` row, one ledger refund entry, one `order.refunded` emit.
6. Affected orders to `refunded`.
7. Zero the counters.
8. Emit `event.cancelled`.

### 4.3 Time zones and DST

- Validate the zone against `zoneinfo.available_timezones()`, else 400. Ship the `tzdata` pip package, since slim images have no zone database.
- Local times match `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$`. Anything else, including offsets and impossible dates, is 400 `validation_error`. Catch `OverflowError`.
- Conversion: `a = local.replace(tzinfo=tz, fold=0)`, `u = a.astimezone(UTC)`. If `u.astimezone(tz).replace(tzinfo=None) != local`, the time is in a gap: 400 `invalid_local_time`. `fold=0` already gives the earlier occurrence on fall back.
- Store the local strings verbatim and echo them. A PATCH of `timezone` alone recomputes both UTC values and rechecks the gap and `ends_at > starts_at`.
- Output is `YYYY-MM-DDTHH:MM:SSZ` with no fractional seconds. Tests may compare `starts_at` as a string (`2027-03-14T10:00` Toronto is `2027-03-14T14:00:00Z`).
- Do not require future dates. Tests need already-started events for `sales_closed`.

### 4.4 Idempotency

- Key: 1 to 255 chars, each in `0x20-0x7E`, else 400.
- The replay lookup runs before any 409 state check. A refund replay must return the original 201, not `already_refunded`.
- Refund fingerprint: `"refund|order_id|sorted ticket_ids"`.
- Promoted orders have no key.

### 4.5 Expiry

- The sweeper selects due ids unlocked, then runs one T4 per order.
- An order GET may show `pending` briefly after expiry. The spec allows it.
- Hourly cleanup of expired sessions and old `login_failures` runs in the same loop.

### 4.6 Waitlist

- Join order of checks: unpublished is 404, ticket type not in the event is 404, started is `sales_closed`, already on the list is `already_on_waitlist`, `remaining > 0` is `not_sold_out`.
- Position is `1 + count(seq < mine)`.
- `inventory.release()` always ends with `promote()`. While free units remain and the list is non-empty: pop the lowest `seq`, create a 1-ticket order (`held += 1` pending, or `sold += 1` paid with a ticket if the price is 0), emit `waitlist.promoted`.
- Promotion runs in the same transaction under the ticket type lock, so `remaining` is never visibly above 0 while anyone waits. That satisfies "public sale only when the waitlist is empty" with no extra state.
- No promotion if the event has started or is not published.

### 4.7 Ledger invariant

- `ledger.append` is the only writer and always runs in the business transaction.
- Tickets snapshot `price_cents` at issue, so a later price PATCH cannot break the refund sums.
- `reconcile.sql` (zero rows means healthy), run after every concurrency test:
  - `sold_count` equals non-void tickets, and `held_count` equals pending item quantities.
  - Ledger gross equals the sum of `total_cents` where `paid_at IS NOT NULL`.
  - Ledger refunded equals the sum of `price_cents` where `refund_id IS NOT NULL`.
  - Exactly one payment entry per paid order with a total above 0.
  - Ticket count equals item quantity for every paid order.
  - A non-empty waitlist implies `remaining = 0`.

### 4.8 Webhooks: logical creation vs HTTP delivery

- **Logical creation (exactly once):** `emit()` runs inside the business transaction. It generates one `event_id`, selects the org's webhooks subscribed to the type, and inserts one `webhook_deliveries` row each with the payload snapshot. `UNIQUE(event_id, webhook_id)` plus the atomic commit means the action and its deliveries exist together or not at all.
- **HTTP delivery (at least once):** the worker claims due rows with `SKIP LOCKED`, sets `locked_until = now() + 15s`, and commits. It then sends, inserts a `webhook_attempts` row, and updates the delivery.
  - 2xx: `delivered`.
  - Otherwise `attempts += 1`. At 5 the state is `failed`. Below 5, `next_attempt_at = now() + base * 2^(attempts-1)`.
- **Restart:** a crash between send and record resends the same `id`, so receivers dedupe on it. `entrypoint.sh` clears stale leases before uvicorn starts, so deliveries resume immediately.
- **Sending:** serialize the body once to bytes, sign `f"{ts}.".encode() + body`, send those exact bytes. Timeout 5 s, `follow_redirects=False`, stream the response and read only the status.
- **Payloads:** `order.paid` `{order}`, `order.refunded` `{order, refund}`, `ticket.checked_in` `{ticket}` through a serializer with no `code` field, `waitlist.promoted` `{order}`, `event.cancelled` `{event}`.

### 4.9 Smaller traps

- **Compose:** pass env through as `${ORDER_HOLD_SECONDS:-600}`, or the test suite cannot override it. Add `extra_hosts: ["host.docker.internal:host-gateway"]`. Publish no DB port.
- **Login limit:** check before verifying. 429 once more than 10 failures are recorded for the lowercased email in 60 s. 429s are not recorded. Unknown emails are counted too. Run a dummy argon2 verify for unknown emails.
- **Check-in:** if the conditional UPDATE hits 0 rows, SELECT to classify. Missing or other event is 404, `checked_in` is `already_checked_in`, `void` is `ticket_void`.
- **`?q=`:** escape `\`, `%`, `_`, then `ILIKE :p ESCAPE '\'`.
- **CSV import:** cap the body by streaming. Over 1,048,576 bytes or over 1,000 data rows is 413. Decode as `utf-8-sig`. Capacity is checked under ticket type locks.
- **CSV export:** minimal quoting, plain header row (amended after the contract audit, DECISIONS 150). Prefix `'` to any cell starting with `=`, `+`, `-`, `@`, tab or CR.
- **Covers:** detect by magic bytes (`\x89PNG\r\n\x1a\n`, `\xff\xd8\xff`). Ignore the filename and `Content-Type`. Serve with `X-Content-Type-Options: nosniff`.
- **Pagination:** fetch `limit + 1`. A non-integer or below-1 limit is 400. Above 100 clamps to 100.
- **Lists:** avoid N+1 by loading items for a page with `= ANY(:ids)`.

## 5. Spec gaps for DECISIONS.md

1. `{event}` means `{"event": {...}}`. Org list items are flat org fields plus `role`.
2. Emails are trimmed and lowercased, and returned lowercased.
3. Rate limit triggers at the 12th attempt (more than 10 recorded failures). Success does not reset it. Tokens are fixed 24 h, and logout revokes only that token.
4. Unknown body fields are 400. Types are strict, with no coercion.
5. `sales_start`/`sales_end` without an offset are treated as UTC. `sales_end <= sales_start` is 400. Null clears a value.
6. Events may be created in the past.
7. 409 order: `event_cancelled`, `idempotency_conflict`, `sales_closed`, `sold_out`. Pay: state 409 before 402. Refund: `invalid_order_state`, `already_refunded`, `ticket_checked_in`.
8. Idempotency keys are unique per user across all routes. The fingerprint includes route and resource. Replays return the stored snapshot. Keys are never purged.
9. Free orders: `expires_at` null, `order.paid` fires, no ledger entry.
10. An explicit refund of free tickets writes a ledger entry of 0.
11. Event cancellation: one refund, ledger entry and webhook per order with an amount above 0. Free and comp tickets are voided silently. Affected orders become `refunded`. Expired and cancelled orders are untouched.
12. Promotion also runs when `quantity` is raised. It ignores the ticket type sales window and stops once the event starts.
13. Waitlist join checks only event start, not the sales window.
14. Ticket type names are not unique. CSV import matches the trimmed exact name and takes the oldest.
15. CSV: `name` is required, a missing header column is 400 for the whole file, blank lines are ignored. Comp tickets consume inventory.
16. Import and cover upload on a cancelled event return 409 `event_cancelled`.
17. Ticket `code` is visible to the buyer, the holder and org members. It is never in webhooks, the CSV export or logs.
18. `cover_url` is the relative path `/api/events/{id}/cover`. The public cover is 404 for unpublished events or when no cover exists.
19. Webhook URLs with userinfo are rejected. An unresolvable host, or a cloud metadata name (`metadata.google.internal`, `metadata`), is 400 at registration unless it is in `WEBHOOK_ALLOWED_HOSTS` (amended after the Fable review; DECISIONS 141). A blocked delivery counts as a failed attempt. Deleting a webhook drops its pending deliveries. No ordering guarantee.
20. Webhook secrets are stored in plaintext, because HMAC needs them.
21. Public routes ignore the `Authorization` header.
22. 413 is evaluated after 401, 404 and 403. JSON bodies over 1 MiB are 413. Strings have length caps (title 200, description 10,000, name 200).
23. Unknown route or wrong method returns 404 `not_found`.
24. Adding a member: an unknown email (404) is evaluated before role validation (400).
25. The DB password lives in compose env, as the spec directs. The DB is not reachable from the host.

Items 3 and 18 are coin flips. Revisit them if an addendum clarifies.

## 6. Security risks and fixes

| Attack | Fix |
|---|---|
| Cross-tenant IDOR on every nested id | Parent-scoped queries only. A parametrized test hits every route as an outsider and expects 404. |
| Role escalation (staff on owner actions) | A single `PERMISSIONS` dict. A test walks the whole permission table. |
| Mass assignment (`role`, `status`, `price`, `org_id`) | `extra='forbid'`. Prices are always read from the DB. |
| Oversell, double pay, double check-in, double refund | Section 4.2, plus the DB CHECK and unique indexes as backstops. |
| SQL injection, LIKE wildcards | Bound parameters only. Semgrep rule: no f-strings in `text()`. |
| SSRF at registration | Resolve with `getaddrinfo` and reject unless every address `is_global`. Unwrap IPv4-mapped IPv6. This covers decimal, hex and octal IPs, `localhost.`, `[::1]`, `0.0.0.0`, `169.254.169.254`, and compose hostnames such as `db`. |
| SSRF by DNS rebinding or redirect | At delivery, resolve, validate, then connect to the validated IP with a `Host` header and SNI set to the hostname. Never follow redirects. |
| Allowlist bypass (`allowed.evil.com`, `evil.com#allowed`, `allowed@evil`) | Parse once, compare the lowercased `hostname` exactly, reject userinfo, and build the request from the parsed parts. |
| User enumeration on login | Same message, dummy hash verify, rate limit keyed on the email string whether or not it exists. |
| Token theft from the DB, reuse after logout | Store the SHA-256 only. Delete the row on logout. Check `expires_at` in SQL. |
| Hashing DoS | Reject passwords over 1,024 chars before hashing. |
| Secrets in logs or responses | Never log bodies or headers. Generic 500 with no trace. Serializers allowlist fields. Webhook list omits `secret`. |
| CSV formula injection | Section 4.9. |
| Upload abuse (HTML or SVG as PNG, oversize via chunked encoding, path traversal) | Magic bytes, streamed size cap, `nosniff`, bytes in the DB, filename ignored. |
| Malformed input causing 500 | Strict models, `SafeStr`, UUID parsing, int bounds, catch-all handler, one Schemathesis run. |
| Request floods (huge JSON, `limit=1e9`, 10,000 item lines) | Body caps, limit clamp, at most 100 lines, at most 1,000 `ticket_ids`. |
| Guessable ids and codes | uuid4 ids. `secrets.token_urlsafe(24)` codes (192 bits). |
| Webhook forgery or replay | 32-byte secret, timestamp in the signed string. |
| Ledger tampering | Trigger blocks UPDATE and DELETE. |
| Config findings | Non-root container, no CORS middleware, `/docs` off unless `ENABLE_DOCS=1`, pinned dependencies, gitleaks clean. |
| Rate-limit bypass by case or whitespace | Normalize the email before keying. |

Do not add any rate limit beyond login. It would fail the load tests.

## 7. Hidden-test simulation, by score at risk

| Rank | Failure | Points at risk | Guard |
|---|---|---|---|
| 1 | Compose does not boot, wrong port, no env passthrough, slow health | All 100 | P0 gate, clean-clone run at P6 |
| 2 | Systematic shape error (wrapper keys, 201 vs 200, error envelope, timestamp format) | Up to 40, plus the speed 10 through the 80% gate | `serializers.py` as the single source; agent C writes tests from the spec only |
| 3 | Error priority or cross-tenant 404 wrong on many routes | 5-10 functional plus security deductions | Pipeline in 4.1, parametrized matrix tests |
| 4 | Oversell | Most of the 15, likely a critical security finding too | CHECK constraint, T1, 200-client test |
| 5 | Ledger imbalance, double pay, double check-in | Rest of the 15 | Unique indexes, `reconcile.sql` |
| 6 | Any 500 under fuzz | Functional plus security | Catch-all handler, Schemathesis run |
| 7 | SSRF or secret leak | 4-8 each | Section 6 |
| 8 | Webhooks unreachable from the container | About 10% of tests | `extra_hosts`, allowlist test |
| 9 | Expiry and waitlist timing flakiness | A few tests | 250 ms sweeper, inline expiry on pay/cancel |
| 10 | Addenda not implemented | Unknown share of 40 | 30-minute buffer, seams in section 9 |

## 8. Traceability matrix

Agent C implements these names. Phase is when the test must be green.

| # | Rule | Test | Phase |
|---|---|---|---|
| R1 | Port 8080, `/api` prefix, health ready under 60 s | `test_health_ready` | P0 |
| R2 | Data survives restart; `down -v` resets | `test_restart_persists` | P0 |
| R3 | Three env vars, defaults, host override | `test_env_override` | P0 |
| R4 | Error envelope on every non-2xx | `test_error_envelope_all` | P0 |
| R5 | Priority 401 > 404 > 403 > 400 > 409 | `test_error_priority_matrix` | P1-P4 |
| R6 | Cross-tenant always 404 | `test_cross_tenant_404_matrix` | P1-P4 |
| R7 | Integer cents, UTC `Z` timestamps | `test_money_and_time_formats` | P1 |
| R8 | Opaque unguessable ids | `test_ids_are_uuid4` | P0 |
| R9 | Pagination: default 50, clamp 100, bad limit or cursor 400, oldest first | `test_pagination_contract` (all lists) | P1-P4 |
| R10 | Malformed input gives 4xx, never 500 | `test_fuzz_no_500` | P5 |
| A1 | Register 201 `{user, token}`, password 10-1,024, slow hash | `test_register` | P0 |
| A2 | Duplicate email 409, case-insensitive | `test_email_taken_ci` | P0 |
| A3 | Login failure 401, identical message | `test_login_uniform_failure` | P0 |
| A4 | Token expires after 24 h | `test_token_expiry_backdated` | P0 |
| A5 | Logout 204, token then 401 | `test_logout_revokes` | P0 |
| A6 | More than 10 failures in 60 s gives 429 even with the right password | `test_login_rate_limit` | P0 |
| A7 | `user` has no hash or token | `test_user_shape` | P0 |
| A8 | `GET /me` | `test_me` | P0 |
| O1 | Create org 201, creator is owner | `test_org_create_owner` | P1 |
| O2 | Slug format, 409 `slug_taken` | `test_slug_rules` | P1 |
| O3 | Org list with caller's role | `test_org_list_roles` | P1 |
| O4 | Org and members visible to members only | `test_org_member_only` | P1 |
| O5 | Add member: owner only, unknown email 404, `already_member` | `test_member_add` | P1 |
| O6 | PATCH/DELETE non-member 404 | `test_member_missing_404` | P1 |
| O7 | `last_owner`, including concurrent mutual demotion | `test_last_owner_race` | P1 |
| O8 | Staff managing members gets 403 | `test_staff_member_mgmt_403` | P1 |
| E1 | Create event as draft, owner or staff | `test_event_create` | P1 |
| E2 | Unknown timezone 400 | `test_tz_unknown` | P1 |
| E3 | Local and UTC times in responses | `test_event_times_both` | P1 |
| E4 | DST gap gives `invalid_local_time` | `test_dst_gap` | P1 |
| E5 | DST overlap resolves to the earlier time | `test_dst_fold_earlier` | P1 |
| E6 | `ends_at` after `starts_at` | `test_end_after_start` | P1 |
| E7 | PATCH changes only sent fields | `test_event_patch_partial` | P1 |
| E8 | Publish needs a ticket type; republish is 200 | `test_publish_rules` | P1 |
| E9 | Any change to a cancelled event gives `event_cancelled` | `test_cancelled_event_locked` | P3 |
| E10 | Public list: published only, `?org=`, unknown slug empty | `test_public_list` | P1 |
| E11 | Public detail 404 for draft or cancelled | `test_public_detail_404` | P1 |
| E12 | Members see all statuses | `test_member_sees_drafts` | P1 |
| E13 | Ticket type bounds, `max_per_order` default 10 | `test_tt_bounds` | P1 |
| E14 | Sales window, closes at event start | `test_sales_window` | P2 |
| E15 | `remaining` = quantity - sold - held | `test_remaining` | P2 |
| E16 | `quantity_below_sold` | `test_quantity_below_sold` | P2 |
| E17 | Cancel is owner only | `test_cancel_owner_only` | P3 |
| E18 | Cancel cascade: void, refund, ledger, pending cancelled, waitlist cleared | `test_cancel_cascade` | P3 |
| E19 | Drafts and started events can be cancelled; no delete route | `test_cancel_any_state` | P3 |
| D1 | Create order 201, hold, `expires_at` | `test_order_create` | P2 |
| D2 | Draft, cancelled or unknown event 404 | `test_order_event_404` | P2 |
| D3 | All-or-nothing `sold_out` | `test_order_all_or_nothing` | P2 |
| D4 | Foreign ticket type 400 | `test_order_foreign_tt` | P2 |
| D5 | Lines merged, `max_per_order_exceeded` | `test_max_per_order_merged` | P2 |
| D6 | `sales_closed` | `test_sales_closed` | P2 |
| D7 | Free order is paid, tickets issued, no ledger | `test_free_order` | P2 |
| D8 | `Idempotency-Key` required and well-formed | `test_idem_key_format` | P2 |
| D9 | Same key and body replays; line order and split ignored | `test_idem_replay` | P2 |
| D10 | Same key, different body 409 | `test_idem_conflict` | P2 |
| D11 | Failed request does not consume the key | `test_idem_failure_reusable` | P2 |
| D12 | Concurrent same key gives one order | `test_idem_race` | P2 |
| D13 | No oversell under concurrency | `test_no_oversell_200_clients` | P2 |
| D14 | Pay: 200, one ledger payment, one ticket per unit | `test_pay_success` | P2 |
| D15 | Decline 402, order stays pending | `test_pay_declined` | P2 |
| D16 | Other card 400 `invalid_card` | `test_pay_invalid_card` | P2 |
| D17 | Pay non-pending 409; concurrent pay charges once | `test_double_pay_race` | P2 |
| D18 | Card number never stored or logged | `test_card_not_persisted` | P5 |
| D19 | Expiry releases inventory | `test_expiry_releases` | P2 |
| D20 | Pay or cancel after `expires_at` 409 | `test_pay_after_expiry` | P2 |
| D21 | Cancel pending releases; non-pending 409 | `test_order_cancel` | P2 |
| D22 | Pay/cancel: buyer only, member 403, other 404 | `test_order_action_perms` | P2 |
| D23 | Order visible to buyer and org members | `test_order_view_perms` | P2 |
| D24 | `/me/orders`, `/me/tickets`, org orders | `test_order_lists` | P2 |
| D25 | Code has at least 128 bits; holder defaults to buyer | `test_ticket_code_holder` | P2 |
| F1 | Refund is owner only | `test_refund_owner_only` | P3 |
| F2 | Refund only paid or partially refunded | `test_refund_state` | P3 |
| F3 | Amount is the sum of ticket prices; void; released | `test_refund_amount_release` | P3 |
| F4 | Status `partially_refunded` then `refunded` | `test_refund_status` | P3 |
| F5 | Other-order ticket 400, void 409, checked-in 409, atomic | `test_refund_errors_atomic` | P3 |
| F6 | Refund idempotent, including concurrent | `test_refund_idem_race` | P3 |
| F7 | One ledger entry and `order.refunded` per refund | `test_refund_ledger_webhook` | P4 |
| L1 | Ledger owner only; summary covers the whole org | `test_ledger_summary` | P3 |
| L2 | Ledger append-only | `test_ledger_immutable_trigger` | P3 |
| L3 | Invariant after concurrent buy and refund | `test_ledger_invariant_load` | P3 |
| W1 | Join preconditions and codes | `test_waitlist_join_rules` | P3 |
| W2 | FCFS positions, leave shifts, 404s | `test_waitlist_positions` | P3 |
| W3 | Release promotes first in line to a 1-ticket pending order | `test_waitlist_promote` | P3 |
| W4 | Price 0 promotion is paid | `test_waitlist_promote_free` | P3 |
| W5 | One per unit; expired or cancelled promotion passes on | `test_waitlist_chain` | P3 |
| W6 | Public sale only when the list is empty | `test_waitlist_no_sniping` | P3 |
| C1 | Check-in sets status and `checked_in_at` | `test_checkin` | P3 |
| C2 | Second check-in 409; concurrent gives one 200 | `test_checkin_race` | P3 |
| C3 | Void 409; unknown or other event 404 | `test_checkin_errors` | P3 |
| C4 | Attendees `?q=`, case-insensitive, literal `%` and `_` | `test_attendee_search` | P4 |
| C5 | Import issues comp tickets | `test_import_valid` | P4 |
| C6 | Invalid rows skipped and reported by row number | `test_import_row_errors` | P4 |
| C7 | Import over `remaining` 409, nothing created | `test_import_sold_out_atomic` | P4 |
| C8 | Over 1 MB or 1,000 rows 413 | `test_import_limits` | P4 |
| C9 | Export columns, all statuses, formula-safe | `test_export_safe` | P4 |
| C10 | PNG and JPEG by content, else 400 | `test_cover_sniff` | P4 |
| C11 | Cover over 5 MB 413 | `test_cover_limit` | P4 |
| C12 | Cover content type, replace, `cover_url` | `test_cover_serve_replace` | P4 |
| H1 | Webhook CRUD, secret shown once, owner only | `test_webhook_crud` | P4 |
| H2 | Deliveries list with `status_code` and `created_at` | `test_deliveries_list` | P4 |
| H3 | Payload shape, stable id, no ticket codes | `test_payload_shape` | P4 |
| H4 | Timestamp and signature headers verify | `test_signature` | P4 |
| H5 | Slow receiver does not slow the API | `test_async_delivery` | P4 |
| H6 | Failure rules, no redirects, 5 attempts with backoff | `test_retry_schedule` | P4 |
| H7 | One logical delivery under concurrency and restart | `test_exactly_once_restart` | P4 |
| H8 | http and https only | `test_url_scheme` | P4 |
| H9 | Private targets rejected at registration and delivery | `test_ssrf_matrix` | P4 |
| H10 | Allowlist exact, case-insensitive | `test_allowed_hosts` | P4 |
| H11 | All five event types fire on the right trigger | `test_event_types_fire` | P4 |
| N1 | p95 under 500 ms at 50 clients on seeded data | `scripts/load.py` | P5 |
| N2 | No secrets in logs or responses | `test_no_secrets_in_logs` | P5 |
| N3 | No hardcoded credentials | gitleaks | P5 |
| TA1 | Root team owner-only (staff and lead 403); 201 `{team}` with `id`, `name`, `parent_team_id` | `test_team_create_root_owner_only` | PA |
| TA2 | Lead of the parent or of an ancestor creates a child team; other members 403; parent from another org 404 | `test_team_create_child_lead` | PA |
| TA3 | Team list and team member list for any org member, paginated; outsider 404 | `test_team_lists` | PA |
| TA4 | Team PATCH and DELETE owner-only (lead 403); rename and reparent | `test_team_patch_delete_owner_only` | PA |
| TA5 | Depth 5: creating or moving so that any team would be at level 6 gives 400 `team_too_deep` | `test_team_depth_limit` | PA |
| TA6 | Parent set to the team itself or a descendant gives 400 `team_cycle` | `test_team_cycle` | PA |
| TA7 | Delete with child teams or events gives 409 `team_not_empty`; delete removes memberships | `test_team_delete_rules` | PA |
| TA8 | Joining a team requires org membership (404); add 201 `{team_id, user, role}`; duplicate 409 `already_member` whatever the role; removing a non-member of the team 404 | `test_team_member_add_remove` | PA |
| TA9 | A lead manages members only in its subtree, and only users already in a team of that subtree; adding a first team or removing a last team is owner-only (403, a lead removing itself included) | `test_team_lead_member_limits` | PA |
| TA10 | Removing a user from the org removes them from all teams; leaving the last team restores access to every event | `test_team_membership_lifecycle` | PA |
| TA11 | Visibility: staff in no team see every event; staff in teams see no-team events and their subtrees' events; never upward or sideways | `test_team_visibility_tree` | PA |
| TA12 | An event the staff member can't see is 404 on every route that takes the event or something inside it (event GET/PATCH/publish, ticket types, its orders via `/orders/{id}` GET/pay/cancel); visible but not allowed is 403 | `test_team_invisible_404_matrix` | PA (extended at P3/P4) |
| TA13 | The org event list and the org order list are filtered by the same rule | `test_team_lists_filtered` | PA (attendees, CSV, ledger at P3/P4) |
| TA14 | Event `team_id` settable on create and update, returned on every event object (public routes too); a team of another org or unknown is 404 | `test_event_team_id_field` | PA |
| TA15 | On create, staff in teams may set no team or a team whose events they cover (else 403); staff in no team may set any team of the org | `test_event_team_create_perms` | PA |
| TA16 | Changing an event's `team_id`: org owner, or lead of both the current and the new team; leads can't move to no team; anyone else who can see the event 403 | `test_event_team_move_perms` | PA |
| TA17 | Owners keep full access even when in teams; public routes and buyers' own orders and tickets are unaffected | `test_team_owner_public_unaffected` | PA |
| TA18 | Concurrent reparenting never creates a cycle or a team deeper than 5 (A under B and B under A at once: exactly one wins) | `test_team_tree_race` | PA |
| TA19 | A lead can refund orders only for events it leads; covered but not led 403 | `test_lead_refunds` | P3 |
| TA20 | A lead's ledger has only entries for events it leads and `summary` covers the same entries; non-lead staff 403 | `test_lead_ledger` | P3 |
| TA21 | A lead creates, lists and deletes only its own webhooks (others 404); owners see all | `test_lead_webhooks_crud` | P4 |
| TA22 | A lead's webhook receives only events for events it leads when they fire; nothing after its membership is removed | `test_lead_webhook_filtering` | P4 |
| TA23 | The org order list is strictly filtered by visibility (a staff buyer in teams doesn't see their own order there); buyers still see their own orders via `/me/orders` and `GET /orders/{id}` | `test_org_orders_strict_buyer_me` | P3 |
| TA24 | Event `team_id: ""` on create and PATCH is 404, the same as any malformed id | `test_event_team_id_empty_404` | P3 |
| TA25 | Event create/PATCH: body validation 400 comes before the team permission 403 | `test_event_body_400_before_team_403` | P3 |
| FT1 | `fee_cents` 0–100,000,000 on ticket type create/PATCH (default 0); `tax_rate_bps` 0–2,500 on event create/PATCH (default 0); both on public responses | `test_fee_tax_fields` | PB1 |
| FT2 | Per-ticket `price_paid_cents`, `fee_cents`, `tax_cents` with half-up tax rounding | `test_ticket_pricing_rounding` | PB1 |
| FT3 | Order `subtotal/discount/fees/tax/total_cents`, sums over tickets | `test_order_totals` | PB1 |
| FT4 | Free only when total 0; price 0 + fee is pending | `test_free_only_total_zero` | PB1 |
| FT5 | Later price/fee/tax changes don't touch existing orders | `test_pricing_snapshot` | PB1 |
| FT6 | Refund returns price_paid + tax; `refunded_cents`; refund amount is their sum | `test_refund_excludes_fee` | PB1 |
| FT7 | Event cancel returns price_paid + fee + tax | `test_cancel_refunds_fee` | PB1 |
| FT8 | Ledger payment = total; summary `fees_cents`/`tax_cents`; gross/refunded invariant | `test_ledger_fees_tax` | PB1 |
| FT9 | Waitlist promotion priced with fee and tax; free only at total 0 | `test_promotion_pricing` | PB1 |
| PC1 | Promo CRUD: 201/200 shapes, code upper-cased, owner+staff, visibility 404/403 | `test_promo_crud` | PB2 |
| PC2 | Field validation; other event's ticket type 400; `promo_code_taken` (case-insensitive) | `test_promo_validation` | PB2 |
| PC3 | PATCH only 3 fields (else 400); `max_redemptions_below_used` | `test_promo_patch` | PB2 |
| PC4 | `invalid_promo_code` for unknown/inactive/window/ineligible, same message | `test_promo_invalid_same_message` | PB2 |
| PC5 | Percent floor and amount min(); only eligible types; fees never discounted | `test_promo_discount_math` | PB2 |
| PC6 | `promo_code_exhausted`; `promo_code_already_used` while pending or paid | `test_promo_limits` | PB2 |
| PC7 | Expiry/cancel releases the redemption; refund doesn't | `test_promo_release` | PB2 |
| PC8 | Idempotency: code in fingerprint; replay not counted | `test_promo_idempotency` | PB2 |
| PC9 | Concurrent: never above max, never twice per user | `test_promo_redemption_race` | PB2 |
| TR1 | Transfer 200: new holder, new code, count+1, keeps id/order/seat/prices | `test_transfer_basic` | PB3 |
| TR2 | Holder-only GET and POST (buyer after transfer 404) | `test_transfer_holder_only` | PB3 |
| TR3 | `ticket_void`, `ticket_checked_in`, `transfer_closed`, to_email 400s | `test_transfer_errors` | PB3 |
| TR4 | 4th transfer `transfer_limit_reached` | `test_transfer_limit` | PB3 |
| TR5 | Old code check-in 404; `/me/tickets` moves | `test_transfer_old_code_dead` | PB3 |
| TR6 | Buyer's `GET /orders/{id}` **and `GET /me/orders`** omit code for tickets held by others (holder_email shown); org sees it | `test_transfer_code_hidden`, `test_me_orders_code_hidden` | PB3 |
| TR7 | Race: transfer vs check-in, vs refund, vs transfer, exactly one winner | `test_transfer_races` | PB3 |
| TR8 | Refunded transferred ticket becomes void for the new holder | `test_transfer_then_refund` | PB3 |
| ST1 | Seated type create (`seats` xor `quantity`), label rules, `seated`, `remaining` | `test_seated_type_create` | PB4 |
| ST2 | PATCH seats/quantity on seated 400 | `test_seated_patch_400` | PB4 |
| ST3 | Seat map: public, published only, `{label,status}` in creation order, paginated | `test_seat_map` | PB4 |
| ST4 | Order line seat validation 400s; `max_per_order` counts seats | `test_seat_line_validation` | PB4 |
| ST5 | `seat_unavailable`, nothing held | `test_seat_unavailable_atomic` | PB4 |
| ST6 | Seat order ignored for idempotency | `test_seat_idempotency_order` | PB4 |
| ST7 | Tickets carry `seat` (null when unseated); transfer keeps it | `test_ticket_seat_field` | PB4 |
| ST8 | Freed seat (refund/expiry/cancel) is available or goes to the waitlist | `test_seat_release_waitlist` | PB4 |
| ST9 | Concurrent overlapping orders: no seat twice, no 500, no timeout | `test_seat_overlap_race` | PB4 |

PB4 coverage: `tests/contract/test_seats.py` (ST1–ST8, release/promotion and promo pricing), `tests/concurrency/test_seats_concurrency.py` (ST9), and `tests/security/test_seats_security.py` (seat map scoping and error priority).

R5 (priority), R6 (cross-tenant) and R9 (pagination) also cover the 7 team routes from PA and the 6 P3 routes (refund, ledger, cancel, check-in, waitlist join/leave/me).

R5, R6 and R9 also cover the Addendum B routes: the 3 promo code routes (PB2), `GET /tickets/{id}` and `POST /tickets/{id}/transfer` (PB3), and the public seat map (PB4).

## 9. Mandatory, optional, and addenda seams

**Mandatory:** every endpoint, the pipeline, the T1-T12 semantics, the DB backstops, env passthrough, SSRF checks, CSV safety, the three docs, `reconcile.sql`, the concurrency tests.

**Optional, in this order if time remains:**
1. Lazy expiry inside order creation (`SKIP LOCKED`).
2. Unknown-email 404 before role 400 on member add.
3. Hypothesis ledger test.
4. Generated secrets through an init container.
5. Pillow decode of covers.
6. ZAP scan.

**Skip:** Redis, a separate worker service, JWT, ORM models, Alembic, event sourcing, global rate limits, CORS.

**Seams for addenda:**
- New roles or permissions: one line in `PERMISSIONS`.
- New webhook type: one `emit()` call.
- New field or table: `002_*.sql` plus one serializer.
- New inventory rule: `inventory/service.py` only.
- New error code: `errors.py` registry.
- Config change: `settings.py`.
- Ticket transfer (hinted at by `holder_email`) or discount codes: a new module plus one column, with no change to the core.

## 10. Execution rules for Opus

1. Follow the pipeline order in 4.1 in every handler, with no exceptions.
2. All SQL is parameterized `text()`. Counters change only in `inventory/`, the ledger only through `ledger.append`, webhooks only through `emit`.
3. Take locks in the order in 4.2. Use DB `now()`.
4. Response shapes come only from `serializers.py`.
5. A phase is done when its gate passes against the real container, not when the code compiles.
6. Every judgment call goes into `DECISIONS.md` in the same commit.
7. Do not add features, dependencies or abstractions that are not in this plan.
## 11. Addendum A contract (teams), binding for P3 and P4

Full plan: `docs/plans/PA.md`. The single visibility helper is `app/core/visibility.py`, backed by the SQL functions `team_subtree`, `event_covered` and `event_led` in `migrations/002_teams.sql`.

- Every `/orgs/{orgId}/...` handler that touches events, orders, tickets, the ledger or webhooks starts with `org, access = visibility.load_access(ctx)`. `authz.load_org_member` directly is only for org, member and team routes.
- An event in the path is loaded with `visibility.load_event(ctx, access)`; an order in the org path (refunds) with `visibility.load_org_order(ctx, access)`. Both 404 when the row is missing or the caller can't see it. Never a bare `WHERE id = :id AND org_id = :org` for these.
- Role checks: `access.require(action)` (403). Refunds: `access.require_leads(order_row)`. Ledger: `access.require_lead_scope()`, then `event_led(e.team_id, :lead_all, CAST(:lead_teams AS uuid[]))` on both the page and the summary (`**access.params()`).
- Lists of events or things inside events filter with `event_covered(e.team_id, :vis_all, CAST(:vis_teams AS uuid[]))`.
- Webhooks: `access.require_lead_scope()`; create stores `lead_user_id = NULL` for an owner, else the caller; list, delete and deliveries filter `(CAST(:is_owner AS boolean) OR w.lead_user_id = :uid)`; another user's webhook is 404.
- Check-in, attendees, CSV, covers: `load_event` then `access.require("checkin" | "attendees" | "covers.upload")`. Cancel: `load_event` then `access.require("events.cancel")`.
- Every `emit(...)` passes `event_id=`.
- Lock order: idempotency key > org (team tree, team membership and team-reference writes) > event > orders > tickets > ticket types > waitlist > inserts.

## 12. Addendum B contract (promo codes, transfers, seats, fees), phase PB

Full plan: `docs/plans/PB.md`. Built in 4 slices (PB1 fees and tax, PB2 promo codes, PB3 transfers, PB4 seats), each with its own migration (004-007), tests, gate and commit. Migration 010 stays reserved for P4.

- Prices are fixed when the order is created, per unit on `order_items` (`unit_price_cents`, `unit_discount_cents`, `unit_fee_cents`, `unit_tax_cents`), and copied onto each ticket at issue (`price_cents` = price paid, `fee_cents`, `tax_cents`). Tax per ticket is `(price_paid + fee) * bps / 10000`, halves up. An order is free only when `total_cents` is 0.
- Refund pays back `price_paid + tax` per ticket; event cancellation `price_paid + fee + tax`; both via `tickets.refunded_cents`. `refunds.fee_cents`/`tax_cents` record the parts paid back, so the ledger summary's `fees_cents`/`tax_cents` are `paid orders' fees/tax - refunded fees/tax`, under the same lead scope as `summary`.
- Lock order: idempotency key > org > event > orders (id asc) > tickets (id asc) > ticket types (id asc) > seats (only under their ticket type lock) > promo codes (id asc) > waitlist > inserts. Transfer: event FOR SHARE > ticket FOR NO KEY UPDATE.
- Single writers: counters and seat states only in `app/inventory/service.py`; promo `redemptions` and `promo_redemptions` only in `app/promos/service.py`.
- Promo routes use `visibility.load_access` + `load_event`, then the promo scoped by event (404), then `access.require` (403). Ticket routes are holder-only (anyone else 404). The seat map is public (published events only).
- DB backstops: `redemptions <= max_redemptions` CHECK; partial unique `(promo_code_id, user_id) WHERE active`; partial unique `tickets(seat_id) WHERE status <> 'void'`; seat `state = 'available'` iff no order.
R5 (priority), R6 (cross-tenant) and R9 (pagination) also cover the 7 team routes from PA.

## P4 + Addendum B integration traceability

The merged contract extends the historical P4 rows above with Addendum B's seat column, pricing fields and sixth webhook type. Both branch histories remain recorded.

| # | Rule | Test | Phase |
|---|---|---|---|
| MB1 | Subscribe to `ticket.transferred`, alone or with all six types; payload has ticket without code plus from/to email and follows current lead scope | `test_transfer_webhook_subscription_payload_seat`, `test_transfer_webhooks_follow_lead_scope`, `test_webhook_subscribes_to_all_six_event_types` | P4 + B |
| MB2 | Seated import rows are errors; unseated comps have zero price/fee/tax, null seat and atomic inventory capacity | `test_csv_rejects_seated_rows_and_imports_zero_cost_comp_tickets`, `test_seated_only_csv_rows_are_errors_even_when_sold_out`, `test_import_capacity_atomic_with_seated_row_errors` | P4 + B |
| MB3 | Attendees show ticket seat and current holder; shared ticket columns retain all response fields | `test_attendee_list_seats_and_current_holder` | P4 + B |
| MB4 | Export columns are ticket_id,email,name,ticket_type,seat,status,checked_in_at; current holder, every status, no codes and safe cells | `test_csv_export_seat_column_current_holder_and_all_statuses`, `test_export_safe` | P4 + B |

The merge also verifies callback credential privacy with `test_webhook_query_token_absent_from_logs`: a real transfer webhook delivers to a token-bearing URL, and the token must be absent from app logs.
