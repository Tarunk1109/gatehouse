# Gatehouse architecture

Gatehouse is a multi-tenant event ticketing API: one Python process type (FastAPI used only as a router), one Postgres database, and a background worker thread inside each API process. This page describes what the code does today. Every claim comes from `app/`, `migrations/`, `scripts/reconcile.sql`, [`PLAN.md`](PLAN.md) or [`../DECISIONS.md`](../DECISIONS.md).

Contents: [Module map](#module-map-and-boundaries) · [Component diagram](#component-diagram) · [Schema](#schema) · [Request pipeline](#request-pipeline) · [Lock order](#global-lock-order) · [Sequence diagrams](#sequence-diagrams) · [State machines](#state-machines) · [Webhooks](#webhook-outbox-and-delivery-worker) · [Team visibility](#team-visibility-helper)

## Module map and boundaries

```
app/
  main.py          fixed router list, exception handlers, lifespan starts the worker thread
  settings.py      the only reader of environment variables and secret files
  serializers.py   the only place response shapes live (append-only)
  core/            http.py (route wrapper, Ctx), errors.py, db.py, authz.py, visibility.py,
                   validation.py, pagination.py, timeutil.py, security.py, migrate.py
  auth/ orgs/ teams/ events/ promos/ orders/ transfers/ refunds/ ledger/ waitlist/ checkin/
  attendees/ covers/ webhooks/      each: routes.py (+ service.py, schemas.py where needed)
  inventory/service.py   the only code that changes capacity counters and seat states
  worker/                loop.py (per process: one sweeper thread, 3 delivery threads), sweeper.py
migrations/        001 to 007 and 010, plain SQL, applied once by entrypoint.sh
scripts/reconcile.sql   30 invariants; zero rows means healthy
```

| Module | Owns | Boundary (what only this module may do) |
|---|---|---|
| `core/http.py` | Route wrapper, body cap, `Ctx`, commit or rollback, retry on deadlock | Every handler takes the raw `Request` through `Ctx`; no Pydantic body params, no `Depends` validation |
| `core/authz.py` | Bearer authentication, org membership load, the `PERMISSIONS` table | Role to action mapping lives in one dict |
| `core/visibility.py` | `Access`, `load_access`, `load_event`, `load_org_order` | Every org route touching events, orders, tickets, the ledger or webhooks goes through it (Addendum A) |
| `core/db.py` | Engine and `one`/`all_rows`/`scalar`/`execute` helpers | All SQL is parameterized `text()` |
| `inventory/service.py` | `sold_count`, `held_count`, seat `state`, `promote()` | Nothing else writes capacity counters or seat states |
| `ledger/service.py` | `ledger.append` | The only writer of `ledger_entries` |
| `promos/service.py` | `promo_codes.redemptions`, `promo_redemptions` | The only writer of redemptions |
| `webhooks/outbox.py` | `emit()` | The only way a webhook delivery row is created |
| `serializers.py` | All response shapes | New fields are added, existing keys never change |
| `orders/pricing.py` | Pure price, discount and tax arithmetic | No database access |
| `worker/` | Order expiry sweep every 250 ms, webhook delivery tick every 250 ms, hourly cleanup of sessions and old login failures | Reads and writes only through Postgres (leases and `SKIP LOCKED`), so one loop per process is safe |

Money is integer cents. Timestamps go out as `YYYY-MM-DDTHH:MM:SSZ`. State decisions use the database clock `now()`, never the Python clock.

## Component diagram

```mermaid
flowchart LR
    Client["API client"] -->|"HTTP :8080 /api"| Uvicorn

    subgraph App["app container (4 uvicorn workers, non-root user)"]
        Uvicorn["uvicorn + FastAPI router<br/>app/main.py"] --> Wrapper["route wrapper<br/>core/http.py"]
        Wrapper --> Authz["authz + visibility<br/>core/authz.py, core/visibility.py"]
        Authz --> Routes["routes.py per module"]
        Routes --> Services["service.py per module"]
        Services --> Inventory["inventory/service.py<br/>(counters, seats, promote)"]
        Services --> Ledger["ledger/service.py<br/>(append only)"]
        Services --> Promos["promos/service.py"]
        Services --> Outbox["webhooks/outbox.py<br/>emit()"]
        Routes --> Serializers["serializers.py"]
        Worker["sweeper thread +<br/>3 delivery threads"] --> Services
        Worker --> Delivery["webhooks/delivery.py<br/>+ ssrf.py"]
    end

    Wrapper -->|"psycopg 3, SQLAlchemy Core text()"| DB[("Postgres 16<br/>db container")]
    Inventory --> DB
    Ledger --> DB
    Outbox --> DB
    Delivery -->|"leases, attempts"| DB
    Delivery -->|"POST, pinned IP, no redirects"| Receiver["customer webhook receiver"]

    Init["init container<br/>(one-shot)"] -->|"DB password and cursor secret files"| Secrets[("secrets volume")]
    Secrets -.->|"read only"| DB
    Secrets -.->|"read only"| App
```

Compose has three services: `init` (generates a random DB password and the cursor-signing secret into the `secrets` volume on first start), `db` (Postgres 16, port not published, password read from a file) and `app` (published on `${APP_PORT:-8080}`). `entrypoint.sh` runs `python -m app.core.migrate` (advisory-locked, one transaction per migration file, then clears stale webhook leases) before starting uvicorn.

## Schema

Tables and key relationships, from `migrations/001` to `007` and `010`. Every listed table also has `id uuid` and `created_at`; tables paginated by the API also have `seq bigserial` (see [Request pipeline](#request-pipeline)). Only the columns that carry the design are shown.

```mermaid
erDiagram
    users ||--o{ sessions : "token_hash"
    users ||--o{ memberships : ""
    organizations ||--o{ memberships : ""
    organizations ||--o{ teams : ""
    teams ||--o{ teams : "parent_team_id"
    teams ||--o{ team_memberships : ""
    memberships ||--o{ team_memberships : "org_id, user_id"
    organizations ||--o{ events : ""
    teams |o--o{ events : "team_id"
    events ||--o| event_covers : ""
    events ||--o{ ticket_types : ""
    ticket_types ||--o{ seats : ""
    events ||--o{ orders : ""
    users ||--o{ orders : "buyer"
    orders ||--o{ order_items : ""
    ticket_types ||--o{ order_items : ""
    orders ||--o{ order_seats : ""
    seats ||--o{ order_seats : ""
    orders ||--o{ tickets : "NULL for complimentary"
    ticket_types ||--o{ tickets : ""
    seats |o--o{ tickets : "seat_id"
    orders ||--o{ refunds : ""
    refunds |o--o{ tickets : "refund_id"
    orders ||--o{ ledger_entries : ""
    refunds |o--o| ledger_entries : "refund_id"
    users ||--o{ idempotency_keys : "per user"
    ticket_types ||--o{ waitlist_entries : ""
    users ||--o{ waitlist_entries : ""
    events ||--o{ promo_codes : ""
    promo_codes ||--o{ promo_redemptions : ""
    orders ||--o| promo_redemptions : ""
    organizations ||--o{ webhooks : ""
    users |o--o{ webhooks : "lead_user_id"
    webhooks ||--o{ webhook_deliveries : ""
    webhook_deliveries ||--o{ webhook_attempts : ""

    users {
        uuid id PK
        text email UK "lowercase CHECK"
        text password_hash "argon2id"
    }
    sessions {
        bytea token_hash PK "SHA-256 of the token"
        timestamptz expires_at
    }
    login_failures {
        bigserial id PK
        text email "idx email, created_at"
    }
    memberships {
        uuid org_id PK
        uuid user_id PK
        text role "owner or staff"
    }
    teams {
        uuid id PK
        smallint depth "CHECK 1 to 5"
        uuid parent_team_id FK "same org"
    }
    team_memberships {
        uuid team_id PK
        uuid user_id PK
        text role "lead or member"
    }
    events {
        uuid id PK
        text status "draft, published, cancelled"
        timestamptz starts_at "CHECK ends_at > starts_at"
        int tax_rate_bps "CHECK 0 to 2500"
    }
    ticket_types {
        uuid id PK
        int price_cents
        int fee_cents
        int quantity
        int sold_count
        int held_count "CHECK sold + held <= quantity"
        bool seated
    }
    seats {
        uuid id PK
        text label_key UK "with ticket_type_id"
        text state "available, held, sold"
        uuid order_id FK "set iff not available"
    }
    orders {
        uuid id PK
        text status
        bigint total_cents "CHECK total = subtotal - discount + fees + tax"
        timestamptz expires_at
        text promo_code
    }
    order_items {
        uuid order_id PK
        uuid ticket_type_id PK
        int quantity
        int unit_price_cents
        int unit_discount_cents
        int unit_fee_cents
        int unit_tax_cents
    }
    tickets {
        uuid id PK
        text code UK "192 random bits"
        text holder_email
        text status "valid, void, checked_in"
        bigint refunded_cents "set iff void"
        int transfer_count "CHECK 0 to 3"
        uuid seat_id FK "unique while not void"
    }
    refunds {
        uuid id PK
        bigint amount_cents
        text reason "refund or event_cancelled"
        uuid_array ticket_ids
    }
    ledger_entries {
        uuid id PK
        text type "payment or refund"
        bigint amount_cents
        uuid refund_id FK "append-only trigger"
    }
    idempotency_keys {
        uuid user_id PK
        text key PK
        text fingerprint
        jsonb response_body
    }
    waitlist_entries {
        uuid id PK
        bigserial seq "order in line"
    }
    promo_codes {
        uuid id PK
        text code "unique per event"
        int redemptions "CHECK <= max_redemptions"
    }
    promo_redemptions {
        uuid id PK
        bool active "unique per user and code while active"
    }
    webhooks {
        uuid id PK
        text secret
        uuid lead_user_id FK "NULL means org-wide"
    }
    webhook_deliveries {
        uuid id PK
        uuid event_id "payload id, UNIQUE with webhook_id"
        text state "pending, delivered, failed"
        int attempts
        uuid lease_token
    }
    webhook_attempts {
        uuid id PK
        int status_code "NULL when no response"
    }
```

Not drawn: `order_seats` (which seats an order bought, never changes), `schema_migrations`, and the three SQL functions in migration 002 (`team_subtree`, `event_covered`, `event_led`). Migration 010 only adds `webhook_deliveries.lease_token`.

Backstops that hold even if application code is wrong are listed with the tests that exercise them in [`SECURITY.md`](SECURITY.md#database-level-backstops).

## Request pipeline

Every route is an `async def` wrapper (`endpoint()` in `app/core/http.py`). It reads the raw body with a per-route cap and records oversize instead of raising, then runs the synchronous handler in the threadpool. The handler always runs these steps in order, and the first failure wins:

```mermaid
flowchart TD
    A["read body, capped (1 MiB JSON, larger for uploads)"] --> B["1. ctx.user(): bearer token<br/>401 unauthenticated"]
    B --> C["2. load org, membership and every nested resource<br/>scoped by parent and visibility<br/>404 not_found"]
    C --> D["3. role check (PERMISSIONS, leads)<br/>403 forbidden"]
    D --> E["4. parse body, Idempotency-Key, query<br/>413 payload_too_large, then 400 validation_error"]
    E --> F["5. service call<br/>409 state conflicts, 402 payment_declined last"]
    F --> G["commit, return response"]
    B -.-> X["error envelope"]
    C -.-> X
    D -.-> X
    E -.-> X
    F -.-> X
```

Wrapper rules (`_execute` in `app/core/http.py`, `app/core/db.py`):

- **Raise to roll back, return to commit.** A handler that returns an `ApiError` commits first and then responds. That is how "expire the order, commit, then 409" and "record the login failure, then 401" work.
- **Retry** the whole handler up to 3 times on a serialization failure (`40001`) or deadlock (`40P01`).
- **Timeouts** `lock_timeout=5s` and `statement_timeout=10s` on every connection. Pool 16 plus 4 overflow per process; the threadpool limiter is 16 tokens.
- **Errors** log only the exception class and the route, never exception text, bodies or headers.
- **Pagination** uses keyset paging on `(scope, seq)`; the cursor is the last `seq` signed with HMAC-SHA256 under the persistent cursor secret.
- **Trailing slash, unknown route, wrong method** are all `404 not_found`.

## Global lock order

Locks are always taken in this order (CLAUDE.md rule 5, extended by DECISIONS P-6 and P-10):

1. idempotency key insert
2. organization row: `FOR NO KEY UPDATE` for team tree and team membership changes, `FOR SHARE` for event writes that set `team_id`
3. event row: `FOR SHARE` for anything touching orders, tickets or inventory; `FOR NO KEY UPDATE` for publish, PATCH and cancel
4. orders, id ascending
5. tickets, id ascending
6. ticket types, id ascending (`inventory.lock_ticket_types`)
7. seats (only while holding their ticket type lock)
8. promo codes, id ascending
9. waitlist rows
10. inserts

Rules that make this safe: row mutexes use `FOR NO KEY UPDATE` so foreign-key inserts never block; the sweeper uses `SKIP LOCKED` on event and order; transfers take event `FOR SHARE` then the ticket; the login rate limit uses a separate transaction-scoped advisory lock per normalized email. All state decisions use `now()` from the database.

Why promo rows come after ticket types: releasing an order already holds ticket type locks when it gives a redemption back, so creating an order takes ticket types first, then the promo row (DECISIONS P-10).

## Sequence diagrams

### Create order (`POST /api/events/{id}/orders`)

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant R as orders/routes
    participant S as orders/service
    participant I as inventory
    participant P as promos
    participant DB as Postgres
    participant O as outbox emit

    C->>R: POST items, promo_code, Idempotency-Key
    R->>DB: auth (401), event published? (404)
    R->>R: parse body (413, 400), merge lines, validate seats
    R->>S: create_order(lines, promo_code, seats)
    S->>DB: load key by (user, key)
    alt same fingerprint
        S-->>C: replay stored 201
    end
    S->>DB: ticket types unlocked: foreign type 400, max_per_order 400
    S->>P: find_usable (invalid_promo_code 400)
    S->>DB: INSERT idempotency key ON CONFLICT DO NOTHING
    S->>DB: event FOR SHARE, started? sales_closed 409
    S->>I: lock ticket types in id order
    S->>S: sales window per line (sales_closed 409)
    S->>I: reserve (sold_out 409, seat_unavailable 409)
    S->>P: claim promo FOR NO KEY UPDATE (already_used, exhausted 409)
    S->>DB: INSERT order (pending hold, or paid when total is 0), seats, redemption, items
    opt total is 0
        S->>DB: issue tickets
        S->>O: emit order.paid
    end
    S->>DB: store response snapshot on the key row
    S-->>C: 201 {order, tickets}
    Note over S,DB: any failure rolls back, so the key is not consumed
```

### Pay (`POST /api/orders/{id}/pay`)

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant R as orders/routes
    participant S as orders/service
    participant I as inventory
    participant L as ledger.append
    participant O as outbox emit
    participant DB as Postgres

    C->>R: POST card_number
    R->>DB: auth, order lookup (404), buyer? (403 if only a member)
    R->>R: body 400, card is one of the two test cards (invalid_card 400)
    R->>S: pay
    S->>DB: event FOR SHARE, order FOR NO KEY UPDATE
    alt order not pending
        S-->>C: 409 invalid_order_state
    else expires_at <= now()
        S->>I: release held units (and promote waitlist)
        S->>DB: order = expired, COMMIT
        S-->>C: 409 invalid_order_state
    else declined test card
        S-->>C: 402 payment_declined (nothing written)
    else approved
        S->>I: lock ticket types, confirm (held becomes sold, seats held to sold)
        S->>DB: order paid, card_last4 only
        S->>DB: issue one ticket per unit
        S->>L: append payment (only when total > 0)
        S->>O: emit order.paid
        S-->>C: 200 {order, tickets}
    end
```

### Refund (`POST /api/orgs/{org}/orders/{order}/refunds`)

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant R as refunds/routes
    participant S as refunds/service
    participant I as inventory
    participant L as ledger.append
    participant O as outbox emit
    participant DB as Postgres

    C->>R: POST ticket_ids, Idempotency-Key
    R->>DB: load_access, load_org_order via visibility (404)
    R->>R: owner or lead of the event (403), body and key (400)
    R->>S: refund
    S->>DB: stored key with same fingerprint? replay stored 201
    S->>DB: tickets all belong to this order? (400)
    S->>DB: claim idempotency key
    S->>DB: event FOR SHARE, order FOR NO KEY UPDATE
    S->>DB: order paid or partially_refunded? (409 invalid_order_state)
    S->>DB: lock tickets in id order: void gives already_refunded, checked_in gives ticket_checked_in
    S->>I: lock ticket types in id order
    S->>DB: tickets = void, refunded_cents = price + tax (fee not refunded)
    S->>DB: INSERT refund, point tickets at it
    S->>L: append refund entry (same amount)
    S->>I: release sold units, which promotes the waitlist
    S->>DB: order = refunded or partially_refunded
    S->>O: emit order.refunded {order, refund}
    S->>DB: store response snapshot
    S-->>C: 201 {refund, order}
```

### Event cancel (`POST /api/orgs/{org}/events/{event}/cancel`)

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant R as events/routes
    participant S as events/service
    participant I as inventory
    participant W as waitlist
    participant F as refunds.record_refund
    participant O as outbox emit
    participant DB as Postgres

    C->>R: POST cancel
    R->>DB: load_event via visibility (404), owner only (403)
    R->>S: cancel_event
    S->>DB: event FOR NO KEY UPDATE (cancelled gives 409 event_cancelled)
    S->>DB: lock open orders, id ascending
    S->>DB: event = cancelled
    S->>DB: pending orders = cancelled
    S->>DB: every non-void ticket = void, refunded_cents = price + fee + tax
    S->>I: lock ticket types in id order
    S->>DB: release promo redemptions of the cancelled pending orders
    S->>W: delete every waitlist entry (nobody is promoted)
    loop each order with amount > 0
        S->>F: one refund row and one ledger refund entry
    end
    S->>DB: paid and partially_refunded orders = refunded
    S->>I: clear counters to zero, seats available
    loop each refund
        S->>O: emit order.refunded
    end
    S->>O: emit event.cancelled (last)
    S-->>C: 200 {event}
```

### Waitlist promotion (release path)

Every release (cancel, expiry, refund, quantity increase) ends in `inventory.promote`, under the same ticket type locks.

```mermaid
sequenceDiagram
    autonumber
    participant X as cancel, expire, refund or quantity PATCH
    participant I as inventory.release / set_quantity
    participant P as inventory.promote
    participant W as waitlist
    participant O as orders/service
    participant E as outbox emit
    participant DB as Postgres

    X->>I: give units back (ticket types already locked)
    I->>DB: counters down, seats available
    I->>P: promote(locked ticket types)
    loop while remaining > 0 and someone waits
        P->>W: promotion_tax_rate (None if event unpublished or started)
        P->>W: pop_first (lowest seq)
        P->>DB: counters up (held, or sold when the unit total is 0)
        W->>O: create 1-ticket order at current price, fee and tax, no promo
        opt seated type
            W->>DB: hold the lowest available seat
        end
        opt total is 0
            W->>DB: issue ticket
            W->>E: emit order.paid
        end
        W->>E: emit waitlist.promoted {order}
    end
    Note over P: remaining never shows above 0 while anyone waits
```

### Transfer (`POST /api/tickets/{id}/transfer`)

```mermaid
sequenceDiagram
    autonumber
    participant C as Holder
    participant R as transfers/routes
    participant S as transfers/service
    participant O as outbox emit
    participant DB as Postgres

    C->>R: POST to_email
    R->>DB: ticket whose holder_email is the caller (404 for anyone else)
    R->>R: body 400 (valid email, not the current holder)
    R->>S: transfer
    S->>DB: event FOR SHARE
    S->>DB: ticket FOR NO KEY UPDATE
    alt holder changed meanwhile
        S-->>C: 404
    else void
        S-->>C: 409 ticket_void
    else checked in
        S-->>C: 409 ticket_checked_in
    else event not published or started
        S-->>C: 409 transfer_closed
    else transfer_count is 3
        S-->>C: 409 transfer_limit_reached
    else
        S->>DB: holder_email, holder_name = NULL, NEW code, transfer_count + 1
        S->>O: emit ticket.transferred {ticket without code, from_email, to_email}
        S-->>C: 200 {ticket} with the new code
    end
```

The races resolve on the ticket row lock: a check-in with the old code re-evaluates `code = :old AND status = 'valid'` after the transfer commits and finds nothing (404); a refund that commits first makes the transfer see `void`; the loser of two simultaneous transfers is no longer the holder (404).

## State machines

### Order

```mermaid
stateDiagram-v2
    [*] --> pending: create, total > 0 (hold ORDER_HOLD_SECONDS)
    [*] --> paid: create, total = 0 (free order) or free waitlist promotion
    pending --> paid: pay
    pending --> cancelled: buyer cancels, or event cancelled
    pending --> expired: sweeper, or inline on pay or cancel after expires_at
    paid --> partially_refunded: refund some tickets
    paid --> refunded: refund all tickets, or event cancelled
    partially_refunded --> partially_refunded: refund more, some tickets still live
    partially_refunded --> refunded: last live ticket refunded, or event cancelled
    cancelled --> [*]
    expired --> [*]
    refunded --> [*]
```

`reconcile.sql` checks that `paid` has no void tickets, `refunded` has no live ones, `partially_refunded` has both, and `pending`, `cancelled` and `expired` have no tickets at all.

### Ticket

```mermaid
stateDiagram-v2
    [*] --> valid: issued at pay, at a free order, or by CSV import (complimentary)
    valid --> valid: transfer (new code, transfer_count + 1, at most 3)
    valid --> checked_in: check-in with the code
    valid --> void: refund, or event cancelled
    checked_in --> void: event cancelled only (a refund is refused, ticket_checked_in)
    void --> [*]
```

`void` always carries `refunded_cents` and the other states never do (DB CHECK `tickets_void_has_refunded_cents`).

### Seat

```mermaid
stateDiagram-v2
    [*] --> available: seat created with its seated ticket type
    available --> held: pending order created
    available --> sold: free order created (total 0)
    held --> sold: pay
    held --> available: order expired or cancelled
    sold --> available: refund
    held --> available: event cancelled
    sold --> available: event cancelled
    note right of available
        A freed seat goes straight to the first waitlist entry
        (a new held or sold order) when someone is waiting.
    end note
```

DB checks: a seat has an `order_id` if and only if it is not `available`, and a live ticket is unique per seat.

### Promo redemption

```mermaid
stateDiagram-v2
    [*] --> active: order created with the code (redemptions + 1)
    active --> active: order paid, partially refunded or refunded (a refund never releases)
    active --> released: pending order expired, cancelled by the buyer, or cancelled by an event cancel
    released --> [*]
```

A released redemption lets the same user use the code again; the unique index is partial on `active`, so a new redemption row is allowed.

## Webhook outbox and delivery worker

**Logical creation (exactly once).** `emit()` runs inside the business transaction. It generates one payload id and inserts one `webhook_deliveries` row per subscribed webhook, with the payload snapshot. `UNIQUE (event_id, webhook_id)` plus the atomic commit means an action and its deliveries exist together or not at all. A webhook created by a lead only receives events whose team that lead leads at that moment.

**HTTP delivery (at least once).** The worker claims one due row at a time with `FOR NO KEY UPDATE SKIP LOCKED`, sets `locked_until = now() + 15 s` and a `lease_token`, commits, then sends outside any transaction. It records the attempt only if the lease token still matches, so a reclaimed lease cannot be completed by an older worker.

```mermaid
flowchart TD
    Act["business action<br/>(order.paid, order.refunded, ticket.checked_in,<br/>waitlist.promoted, event.cancelled, ticket.transferred)"] -->|"inside the transaction"| Emit["emit(): one payload id,<br/>one delivery row per subscribed webhook"]
    Emit --> Commit["commit"]
    Commit --> Row[("webhook_deliveries<br/>state = pending")]

    Tick["worker tick, every 250 ms"] --> Claim["claim due row<br/>FOR NO KEY UPDATE SKIP LOCKED<br/>lease 15 s + lease_token, commit"]
    Row --> Claim
    Claim --> Resolve["resolve host, check every address<br/>(is_global, IPv4-mapped unwrapped,<br/>allowlist exact and case-insensitive)"]
    Resolve -->|"blocked or DNS failure"| Fail["failed attempt"]
    Resolve -->|"ok"| Send["POST to the validated IP<br/>Host header = hostname, SNI = hostname<br/>5 s absolute deadline, no redirects,<br/>read status only"]
    Send --> Result{"2xx?"}
    Result -->|"yes"| Done["state = delivered"]
    Result -->|"no, redirect, timeout"| Fail
    Fail --> Count{"attempts = 5?"}
    Count -->|"yes"| Failed["state = failed"]
    Count -->|"no"| Backoff["next_attempt_at = now() +<br/>WEBHOOK_RETRY_BASE_SECONDS x 2^(attempts-1)"]
    Backoff --> Row
    Send -.-> Attempt[("webhook_attempts<br/>status_code, created_at")]
```

```mermaid
stateDiagram-v2
    [*] --> pending: emit() in the business transaction
    pending --> delivered: 2xx
    pending --> pending: failure, attempts < 5, backoff
    pending --> failed: failure on attempt 5
    delivered --> [*]
    failed --> [*]
```

Details that matter: the signature is `HMAC-SHA256(secret, timestamp + "." + raw_body)` in `X-Gatehouse-Signature: sha256=<hex>` with `X-Gatehouse-Timestamp`; the body bytes are serialized once and sent exactly; the payload `id` is the same on every retry; ticket codes are never in a payload; the migration runner (called from `entrypoint.sh`) clears stale leases at start so retries resume at once after a restart; the response body is never read; exception text is never stored; HTTPX informational logging is suppressed because it prints full callback URLs (decision 129).

## Team visibility helper

`app/core/visibility.py` is the one place that decides what a member can see (Addendum A). Words: a team's **subtree** is the team plus its descendants; a user **covers** an event if the event has no team or its team is in the subtree of a team the user belongs to; a user **leads** an event if its team is in the subtree of a team where they hold `lead`.

```mermaid
flowchart TD
    Req["org route handler"] --> LA["load_access(ctx)<br/>authz.load_org_member: org + role, 404 for non-members"]
    LA --> AF["access_for(db, org, user, role)"]
    AF -->|"owner"| OwnerAcc["covers_all = true, leads_all = true<br/>(no query)"]
    AF -->|"staff"| Q["one query:<br/>in_team?<br/>covered = team_subtree(all my teams)<br/>led = team_subtree(teams where I am lead)"]
    Q --> StaffAcc["covers_all = not in_team<br/>covered, led as computed<br/>leads_all = false"]
    OwnerAcc --> Access["Access (frozen, once per request)"]
    StaffAcc --> Access
    Access --> LE["load_event / load_org_order<br/>WHERE id AND org_id<br/>AND event_covered(team_id, vis_all, vis_teams)<br/>404 when missing or not covered"]
    LE --> Role["access.require(action): 403<br/>access.require_leads(row), require_lead_scope()"]
    Access --> Lists["lists add<br/>event_covered(...) in WHERE<br/>ledger and lead webhooks use event_led(...)"]
```

| Caller | Covers | Leads |
|---|---|---|
| Org owner (in teams or not) | every event | every event |
| Staff in no team | every event | nothing |
| Staff in at least one team | no-team events and the subtrees of their teams | the subtrees of teams where they are `lead` |
| Plain attendee, buyer | not a member: 404 for org routes; buyers always reach their own orders and tickets (Addendum A rule 9) | nothing |

The predicates are SQL functions (`migrations/002_teams.sql`): `team_subtree(uuid[])` (recursive, depth-guarded at 5), `event_covered(team, all, teams)` and `event_led(team, all, teams)`. They are single-expression SQL functions, so a query never builds SQL by concatenation. The tree itself is protected by `FOR NO KEY UPDATE` on the org row for every tree or membership change, plus DB CHECKs (`depth` 1 to 5, root iff depth 1) and same-org composite foreign keys.

Visibility is computed once per request at the start of the handler and recomputed under the org lock for team management and for event writes that set `team_id` (decision 67). Invisible is 404; visible but not allowed is 403.
