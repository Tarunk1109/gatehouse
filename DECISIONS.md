# Decisions

Judgment calls where the spec is silent or ambiguous, and conflicts between the
plan (`docs/PLAN.md`) and the spec or `CLAUDE.md` amendments. Where they disagree,
the spec wins, then the CLAUDE.md amendments, then the plan.

## Table of contents

Decisions grouped by area. Numbers are the existing decision numbers (`P-n` are plan conflicts). Links go to the section that holds them; a few decisions sit in a section of a different phase, so use the numbers to find them. No entry below was renumbered or edited.

| Area | Decisions | Sections |
|---|---|---|
| Platform and runtime (including validation, cursors, limits, pagination order) | 1 to 9, 34 to 37, P-1 | [Runtime and platform (P0)](#runtime-and-platform-p0), [Review fixes (after P1)](#review-fixes-after-p1) |
| Auth | 10 to 17, P-2 | [Auth (P0)](#auth-p0), [Plan conflicts](#plan-conflicts) |
| Orgs | 18 to 23, 32, 33 | [Orgs and members (P1)](#orgs-and-members-p1), [Events and ticket types (P1)](#events-and-ticket-types-p1) |
| Events and ticket types | 24 to 31, 85, 86, P-3, P-4 | [Events and ticket types (P1)](#events-and-ticket-types-p1), [Plan conflicts (P1)](#plan-conflicts-p1), [Addendum A open items](#addendum-a-open-items-decided-at-p3) |
| Orders | 38 to 50 | [Orders core (P2)](#orders-core-p2) |
| Money: refunds, ledger, cancellation, fees and tax | 72 to 77, 82, 87 to 93 | [Refunds, ledger, waitlist, cancellation, check-in (P3)](#refunds-ledger-waitlist-cancellation-check-in-p3), [Preparing for Addendum B](#preparing-for-addendum-b-decided-at-p3-b-not-implemented-yet), [Fees and tax (Addendum B, PB1)](#fees-and-tax-addendum-b-pb1) |
| Waitlist and check-in | 78 to 81, 83, P-8 | [Refunds, ledger, waitlist, cancellation, check-in (P3)](#refunds-ledger-waitlist-cancellation-check-in-p3), [Plan conflicts (P3)](#plan-conflicts-p3) |
| Teams (Addendum A) | 51 to 71, 84 to 86, P-5 to P-7 | [Plan conflicts (Addendum A)](#plan-conflicts-addendum-a), [Teams (Addendum A, phase PA)](#teams-addendum-a-phase-pa), [Addendum A open items](#addendum-a-open-items-decided-at-p3) |
| Promo codes (Addendum B) | 94 to 105, P-9, P-10 | [Plan conflicts (Addendum B)](#plan-conflicts-addendum-b), [Promo codes (Addendum B, PB2)](#promo-codes-addendum-b-pb2) |
| Reserved seats (Addendum B) | 115 to 124, P-10 | [Reserved seats (Addendum B, PB4)](#reserved-seats-addendum-b-pb4) |
| Transfers (Addendum B) | 106 to 114 | [Transfers (Addendum B, PB3)](#transfers-addendum-b-pb3) |
| Webhooks | 62, 63, 112, 126, 129, and the unnumbered P4 bullets | [P4 edge](#p4-edge), [Teams (Addendum A, phase PA)](#teams-addendum-a-phase-pa), [Transfers (Addendum B, PB3)](#transfers-addendum-b-pb3), [P4 + Addendum B merge](#p4--addendum-b-merge) |
| Attendees, imports and covers | 127, 128, and the unnumbered P4 bullets | [P4 edge](#p4-edge), [P4 + Addendum B merge](#p4--addendum-b-merge) |
| Integration and merges | 125, and the unnumbered P3/P4 bullets | [P3/P4 branch integration](#p3p4-branch-integration), [P4 + Addendum B merge](#p4--addendum-b-merge) |

Quick index by section:

- Plan conflicts: P-1, P-2 (top), P-3, P-4 (P1), P-5 to P-7 (Addendum A), P-8 (P3), P-9, P-10 (Addendum B).
- 1 to 9 runtime and platform; 10 to 17 auth; 18 to 23 orgs and members; 24 to 33 events and ticket types, plus the member rules 32 and 33; 34 to 37 review fixes; 38 to 50 orders core.
- 51 to 71 teams; 72 to 83 refunds, ledger, waitlist, cancellation, check-in; 84 to 86 Addendum A open items; 87 and 88 preparing for Addendum B.
- 89 to 93 fees and tax; 94 to 105 promo codes; 106 to 114 transfers; 115 to 124 reserved seats; 125 to 129 P4 and Addendum B merge.

## Plan conflicts

| # | Plan said | We do | Why |
|---|---|---|---|
| P-1 | Paginate on `(created_at, id)` (PLAN §2) | Every listed table has `seq bigserial`; lists paginate on `(scope, seq)` and the cursor encodes `seq` | Rows inserted in one transaction share `now()`, so `(created_at, id)` orders a batch (one order's tickets, a CSV import) randomly. CLAUDE.md amendment. |
| P-2 | Login 429 from the 12th attempt, "more than 10 recorded failures" (PLAN §4.9, §5.3) | Block when **10 or more** failures for that email are already recorded in the last 60 s, so the **11th** attempt returns 429, even with the right password | The spec says "more than 10 failed logins for one email within 60 seconds returns 429". The human chose the reading closest to that wording: after 10 failures, the next (11th) attempt is refused. It is also the stricter choice against brute force. CLAUDE.md amendment. |

## Runtime and platform (P0)

1. **Stack:** Python 3.12, FastAPI used only as a router (handlers take the raw `Request`), sync SQLAlchemy Core with psycopg 3 and parameterized `text()` SQL, Postgres 16. Four uvicorn workers.
2. **Unknown route and wrong method** both return `404 not_found` with the error envelope.
3. **Unexpected server errors** return `500 {"error": {"code": "internal_error", ...}}`. `internal_error` is the one code not in the spec's table; the spec defines no 5xx code. Only the exception class and route are logged.
4. **Body limits:** JSON bodies over 1 MiB return `413 payload_too_large`. The 413 is raised at the parse step, so it comes after 401, 404 and 403.
5. **Strict input:** unknown body fields are 400; types are strict, with no coercion (`"5"` is not an int, `1.0` is not an int). Strings reject NUL and lone surrogates (400). Empty or non-object JSON bodies are 400. Validation messages name the field and the rule but never echo the input value.
6. **Malformed ids in a path** are 404, not 400.
7. **Secrets** (revised after review): no credential is in the repo. A one-shot compose `init` service writes a random 48-character DB password and a cursor-signing secret into a `secrets` volume on first start, and keeps them on later starts. Postgres reads its password through `POSTGRES_PASSWORD_FILE`; the app reads `DB_PASSWORD_FILE` and `CURSOR_SECRET_FILE` and refuses to start without them. The files are mode 0440 (postgres uid 70 / app gid 10001). `down -v` regenerates both together with the data. The DB port is not published to the host. `docker compose up` still needs no setup.
8. **Docs routes** (`/api/docs`, `/api/openapi.json`) are off unless `ENABLE_DOCS=1`.
9. Every API response carries `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.

## Auth (P0)

10. **Emails** are trimmed and lowercased on register and login, stored lowercased, and returned lowercased. Register requires a basic `local@domain.tld` shape (no full RFC validation, so reserved TLDs like `.test` are accepted), max 254 characters.
11. **Passwords** are 10 to 1,024 characters on register, hashed with argon2id (m=19 MiB, t=2, p=1). The length is checked before hashing.
12. **Login body:** `email` and `password` must be non-empty strings (password at most 1,024 characters), else 400. The email's format is not checked at login: a malformed email simply fails with 401.
13. **Login rate limit** (see P-2): attempts for one email are serialized with a transaction-scoped advisory lock held through the failure count, the password check and the failure or session write, so concurrent guesses cannot exceed the limit. Keyed on the normalized email whether or not the account exists. A 429 is not itself recorded as a failure. A successful login does not clear earlier failures. Unknown emails are verified against a dummy argon2 hash so timing does not reveal whether the account exists.
14. **Login failure message** is identical for an unknown email and a wrong password: `401 unauthenticated`, "Invalid email or password."
15. **Tokens** are opaque 256-bit random strings. Only their SHA-256 is stored. Each expires 24 h after it is issued (no sliding renewal). Logout deletes only the token used for that request; other sessions of the same user stay valid.
16. **Bearer parsing:** the scheme is case-insensitive. Tokens are read only from the `Authorization` header, never from the query string or cookies.
17. **`user` objects** are exactly `{id, email, name, created_at}`. `name` is 1 to 200 characters after trimming.

## Plan conflicts (P1)

| # | Plan said | We do | Why |
|---|---|---|---|
| P-3 | P1 gate: "contract tests for sections A, O, E1-E16" (PLAN §3) | P1 gates on A, O, E1-E13 and the no-orders part of E15 (`remaining == quantity` on a fresh ticket type). E14 (sales window), the held/sold part of E15, and E16 (`quantity_below_sold`) are tested at P2, as the traceability matrix (PLAN §8) already says. The `quantity_below_sold` check itself is implemented at P1. | Those rules can only be observed once orders exist. The plan contradicts itself (§3 vs §8); the matrix is the more specific statement. |
| P-4 | E9 "any change to a cancelled event" is P3 | The `event_cancelled` checks on PATCH, publish and ticket-type writes are coded at P1, tested at P3 when the cancel route exists | Nothing can make an event cancelled before P3. |

## Orgs and members (P1)

18. **Org shape:** `{"org": {id, name, slug, created_at}}`. Org list items are the flat org fields plus the caller's `role`, ordered by when the caller joined.
19. **Org body:** `name` 1 to 200 characters after trimming. `slug` must already match `^[a-z0-9-]{3,40}$`; it is not lowercased or trimmed for you (uppercase is 400).
20. **Member shape:** exactly `{user, role}`. The member list is ordered by join time (the creator first).
21. **Add member:** `email` must be a string (else 400). It is trimmed and lowercased; if no user has it, 404. Only then is `role` checked (`owner` or `staff`, else 400). This follows the spec's priority (404 before 400).
22. **Member PATCH/DELETE ordering:** the target membership lookup (404) runs before the owner check (403), per the pipeline. So staff targeting a non-member gets 404, and staff targeting a member gets 403.
23. **Last owner:** the org row is locked (`FOR NO KEY UPDATE`) before owners are counted, so two owners demoting each other at once leave exactly one owner, and the other request gets 409 `last_owner`. An owner may demote or remove themselves while another owner remains. PATCH to the role the member already has is a 200 no-op.

## Events and ticket types (P1)

24. **Event shape:** `{"event": {id, org_id, title, description, timezone, starts_at_local, ends_at_local, starts_at, ends_at, status, cover_url, created_at}}`. `starts_at_local`/`ends_at_local` are echoed exactly as sent (`2027-03-14T10:00` stays without seconds). `cover_url` is null until a cover is uploaded.
25. **Event body:** `title` 1 to 200 characters after trimming (required), `description` optional (default `""`, max 10,000), `timezone`, `starts_at_local`, `ends_at_local` required. Local times are `YYYY-MM-DDTHH:MM` or `YYYY-MM-DDTHH:MM:SS`; offsets, `Z`, fractions or impossible dates are 400 `validation_error`. Events may be created in the past.
26. **Event PATCH:** only the fields sent change. `null` for any field is 400. `{}` is a 200 no-op. Changing only `timezone` recomputes both UTC times from the stored local strings and re-checks the DST gap and `ends_at > starts_at`. Published events may be edited.
27. **Ticket type shape:** `{id, event_id, name, price_cents, quantity, max_per_order, sales_start, sales_end, remaining, created_at}`. Event detail returns `ticket_types` oldest first, unpaginated.
28. **Ticket type body:** `name` 1 to 200 characters after trimming (required), `price_cents` and `quantity` required, `max_per_order` optional (default 10). `sales_start`/`sales_end` are optional and nullable; ISO 8601 with `Z` or an offset, and a value without an offset is UTC. If both are set, `sales_end` must be after `sales_start` (400). In PATCH, `null` clears a window bound and the order check uses the merged values. Names need not be unique.
29. **Quantity PATCH:** lowering `quantity` to exactly sold + held is allowed; below it is 409 `quantity_below_sold`. The ticket type row is locked while checking.
30. **Publish:** a published event returns 200 unchanged. A draft with no ticket types is 409 `no_ticket_types`. Publish, PATCH and ticket-type writes on a cancelled event are 409 `event_cancelled`, evaluated after body validation (400 first).
31. **Public catalogue:** `GET /api/events?org=` with an unknown or malformed slug returns an empty list. Public routes ignore the `Authorization` header entirely (an invalid token is not a 401). Public event detail has the same `{event, ticket_types}` shape as the member route.
32. **Staff adding a member with an unknown email** gets 403, not 404. The owner check runs before the body is read (pipeline step 3 before step 4), so a non-owner never learns whether an email is registered. The spec's "404 before 403" applies to resources in the path, and the body's email is not one.
33. **Concurrent mutual demotion, serialized:** the last-owner count is checked under the org lock *before* re-checking that the actor is still an owner. So the losing request always gets 409 `last_owner`, whether the two requests overlap or run one after the other. A demoted actor whose change would not hit the last-owner rule gets 403.

## Review fixes (after P1)

34. **Validation messages** name only fields the schema declares. An unknown body field is reported as "unexpected field", without its name, and every message is length-capped.
35. **Cursors** are `payload.signature`: the payload is the last `seq`, and the signature is HMAC-SHA256 (truncated to 128 bits) under the persistent cursor secret. Any cursor the server did not sign is 400. A cursor encodes only a position, so one issued by another list is accepted but simply starts at that position; the tenant filter still comes from the auth context. Cursors stop working after `down -v`, because the secret is regenerated.
36. **`limit`** ignores leading zeros: `0000001` is 1, and any all-zero value is 400.
37. **Trailing slashes** are not redirected: `/api/me/` is `404 not_found`, like any unknown route.

## Orders core (P2)

38. **Order shape:** `{"order": {id, event_id, user_id, status, items, total_cents, expires_at, paid_at, card_last4, created_at}}`. `items` is `[{ticket_type_id, quantity, unit_price_cents}]`, one entry per ticket type (lines merged), in ticket type creation order. `expires_at` is set on pending orders and keeps its value after pay, cancel or expiry; it is `null` for free orders. `paid_at` and `card_last4` are `null` until paid.
39. **Ticket shape:** `{id, order_id, event_id, ticket_type_id, holder_email, holder_name, code, price_cents, status, checked_in_at, created_at}`. `holder_email` defaults to the buyer's email and `holder_name` to the buyer's name. `price_cents` is the unit price when the ticket was issued (a later price PATCH does not change it). Tickets are listed in issue order. `code` is 192 random bits (`token_urlsafe(24)`) and is shown to the buyer, the holder and org members.
40. **Create order body:** `items` is a list of 1 to 100 lines, each exactly `{ticket_type_id: string, quantity: integer >= 1}`. A malformed `ticket_type_id`, a ticket type of another event, or an unknown one is 400 `validation_error`. Lines are merged per ticket type before the `max_per_order` check.
41. **Create order response:** `201 {order, tickets}`. `tickets` is `[]` for a pending order and the issued tickets for a free (total 0) order, which is created `paid` directly with `expires_at: null`, fires `order.paid`, and writes no ledger entry.
42. **Idempotency:** keys are scoped per user across all routes and never purged. The fingerprint covers the route, the event id and the merged lines sorted by ticket type id, so line order and splitting do not matter. A replay returns the stored status and body from the original success, even if the order has changed since. Only a 201 is stored: any failure rolls the key back so it can be reused. Error priority still applies before the replay: 401, then 404 for an event that is no longer published, then 400 for a malformed key.
43. **Create order 409 order:** `idempotency_conflict`, then `sales_closed` (event started, or now outside any line's sales window), then `sold_out`. The sales window is evaluated on the locked ticket type rows, right before the capacity check, so a concurrent window PATCH cannot slip between them (PLAN T1 steps 9 and 10, same lock order).
44. **Pay:** body exactly `{card_number}`; a missing field, extra fields or a non-object body is 400 `validation_error`. Any `card_number` value other than the two test card strings (another string, a number, null) is 400 `invalid_card`, following the spec's "any other value" literally. Then 409 `invalid_order_state` if the order is not pending, then 402 `payment_declined` (nothing written, order stays pending). Success is `200 {order, tickets}`, with one ticket per unit, one `payment` ledger entry for `total_cents`, `card_last4` stored, and `order.paid` fired.
45. **Pay or cancel after `expires_at`:** the request marks the order `expired` and releases its hold, commits, and then returns 409 `invalid_order_state`, even if the sweeper has not reached it yet.
46. **Cancel:** any request body is ignored. `200 {order}` with status `cancelled`; the hold is released immediately.
47. **Order permissions:** the buyer can view, pay and cancel. Any member (owner or staff) of the event's org can view; paying or cancelling someone else's order as a member is 403. Everyone else gets 404. A buyer who is also a member acts as the buyer.
48. **Order lists:** `/me/orders` (the caller's orders) and `/orgs/{orgId}/orders` (owner or staff) return order objects of every status, oldest first. `/me/tickets` returns tickets of every status (including complimentary tickets) whose `holder_email` is the caller's email, oldest first.
49. **Expiry sweeper:** runs every 250 ms in each worker process; it locks the event `FOR SHARE SKIP LOCKED` and the order `FOR NO KEY UPDATE SKIP LOCKED`, re-checks `pending` and `expires_at <= now()`, then expires the order and releases the hold. A GET may show `pending` for up to about a second after expiry.
50. **`reconcile.sql`** is written by the builder, not the test-writer, because it needs the schema, which the test-writer may not read. It returns one row per violated invariant (PLAN §4.7) and nothing when healthy.

## Plan conflicts (Addendum A)

| # | Plan said | We do | Why |
|---|---|---|---|
| P-5 | `emit(db, org_id, type, data)` is a frozen contract (PLAN §1) | `emit(db, org_id, type, data, *, event_id)`: `event_id` is a required keyword | Addendum A filters lead webhooks by the event's team when the event fires. A required keyword makes a P3/P4 call that forgets it fail loudly instead of silently over-delivering. |
| P-6 | Lock order: key > org > event > ... (PLAN §4.2) | Unchanged order, but the org row is now also taken by team tree changes and team membership changes (`FOR NO KEY UPDATE`) and by event writes that set `team_id` (`FOR SHARE`) | Serializes all tree changes per org, so concurrent moves can't form a cycle or exceed depth 5, and a team can't be deleted while an event is being assigned to it. |
| P-7 | Build order P3 next (PLAN §3) | Phase PA (Addendum A) runs before P3 | P3/P4 routes are built on the visibility helper from the start. Plan: `docs/plans/PA.md`. |

## Teams (Addendum A, phase PA)

51. **Shapes:** a team is `{"team": {id, org_id, name, parent_team_id, created_at}}`; team list items are the same object, flat. Team member list items are `{user, role}`. Adding a team member returns `201 {team_id, user, role}`. Every event object, including on public routes, carries `team_id` (null for no team).
52. **Team names** are 1 to 200 characters after trimming and need not be unique, even among siblings.
53. **Team PATCH body** must contain `name`, `parent_team_id` or both ("either, or both"): `{}` is 400. `parent_team_id: null` makes the team a root. `name: null` is 400. Moving a team under its current parent is a no-op.
54. **Ids inside a body** (`parent_team_id`, event `team_id`, team member `user_id`): the body is shape-validated first (400 for wrong types or unknown fields), then the id is looked up; a malformed or unknown id, or one from another org, is 404. Same pattern as decision 21.
55. **Team create check order:** org 404 > caller is neither owner nor lead of any team 403 > body 400 > parent 404 > root needs owner, child needs the caller to lead the parent or an ancestor (403) > `team_too_deep` 400.
56. **Cycle before depth:** on PATCH, `team_cycle` (new parent is the team or a descendant) is checked before `team_too_deep`. Depth counts the moved team's whole subtree: the deepest descendant must stay at level 5 or above.
57. **`team_not_empty`** counts child teams and events in any status (including cancelled).
58. **"That subtree"** for a lead adding members means the union of the subtrees the lead leads: the target team must be in it, and the user must already belong to some team in it. A user in no team, or only in teams outside it, gives 403.
59. **Team member add check order:** team 404 > caller is neither owner nor lead over this team 403 > body 400 > `user_id` not an org member 404 > lead limits 403 > `role` not `lead`/`member` 400 > `already_member` 409. This mirrors decision 21 (target lookup before role value).
60. **Team member remove check order:** team 404 > user not in that team 404 > caller is neither owner nor lead over this team, or (for a lead) it is the user's last team in the org, 403. A lead removing itself follows the same rule.
61. **Who is a lead:** someone who holds the `lead` role in at least one team of the org right now. Lead-only routes (ledger, webhooks) are 403 for staff who lead nothing, including former leads. A lead whose subtree has no events gets an empty ledger with a zero summary.
62. **Webhook ownership:** a webhook created by an org owner is org-wide forever, even if its creator is later demoted. A webhook created by a lead belongs to that lead forever, even if the lead later becomes an owner. Owners list and delete every webhook in the org, including leads'. Another user's webhook is 404 to a lead.
63. **Lead webhook filtering** is evaluated inside the transaction of the action that fires the event, against the event's team and the lead's lead memberships at that moment. Deleting a team or removing the lead does not delete the lead's webhooks.
64. **Moving an event:** sending `team_id` equal to the current value is a no-op and needs no move right. Otherwise the owner can move freely; a lead must lead both the current team and the new one; an event with no team can only be moved by an owner (nobody leads it); a lead can't set null.
65. **Demotion:** an owner demoted to staff who belongs to teams is restricted to covered events immediately.
66. **Team lists** (teams, team members) are visible to every org member and are not filtered by event visibility.
67. **Visibility timing:** visibility is computed once per request at the start of the handler, and recomputed under the org lock for team management and for event writes that set `team_id`. A concurrent move applies from the next request.
68. **Orders and visibility:** the buyer always sees and acts on their own order (rule 9). A non-buyer member who can't see the order's event gets 404 on GET, pay and cancel; one who can see it gets 200 on GET and 403 on pay and cancel.
69. **No-team events are led by nobody,** so refunds on them are owner-only, and they never appear in a lead's ledger.
70. **Team roles** can't be changed in place (there is no PATCH route): remove the member and add them again.
71. **Depth** is stored on each team, with DB CHECKs (`depth` 1-5, root iff depth 1) and same-org composite foreign keys as backstops. `reconcile.sql` also checks `child.depth = parent.depth + 1`.

## P4 edge
- Webhook leases last 15 seconds and carry a fencing token, so a reclaimed lease cannot be completed by an older worker. HTTP is at least once; the logical event id remains stable across recovery.
- A five-second absolute deadline covers DNS, TLS and response headers. Response bodies are never consumed. DNS cancellation abandons only the resolver thread; no request is sent after cancellation.
- Allowlist comparison ignores case only. Unresolvable registration targets are accepted per PLAN section 5 and rejected during delivery until resolvable.
- Multipart envelopes have 64 KiB overhead allowance; exact file-size limits are checked after bounded body streaming by the existing HTTP wrapper.
- CSV imports reuse inventory.reserve(paid=True) without modifying inventory code. Imports lock the event before ticket types; duplicate ticket type names select the oldest exact trimmed match.
- This P4 branch starts from P2/PA with P3 stubs. All-status CSV and all-five-trigger webhook tests intentionally require P3 and remain unmodified.
- Plain non-lead staff receive 403 for existing in-org webhook resources; leads remain restricted to their own webhook IDs (404 for others). Resource lookup still precedes role checking.
## Plan conflicts (P3)

| # | Plan said | We do | Why |
|---|---|---|---|
| P-8 | `reconcile.sql`: "a non-empty waitlist implies `remaining = 0`" (PLAN §4.7) | The check applies only to published events that have not started | PLAN §5.12 stops promotion once the event starts (sales are closed then anyway), so units released after the start stay unsold while people are still listed. Nobody can buy them, so the "no sniping" rule still holds. |

## Refunds, ledger, waitlist, cancellation, check-in (P3)

72. **Refund body:** exactly `{ticket_ids: [...]}`, 1 to 1,000 strings; duplicates are collapsed. A malformed id, an unknown ticket, a ticket of another order or a complimentary ticket is 400 `validation_error`. An empty list is 400.
73. **Refund check order:** org 404 > order not in this org or its event not covered 404 > caller is neither the owner nor a lead of the order's event 403 > body 400 > `Idempotency-Key` 400 > replay of a stored success > ticket not in this order 400 > `idempotency_conflict` 409 > `invalid_order_state` (order not `paid`/`partially_refunded`) > `already_refunded` (any ticket void) > `ticket_checked_in`. When tickets are both void and checked in, `already_refunded` wins.
74. **Refund response:** `201 {refund, order}`. `refund` is `{id, order_id, amount_cents, ticket_ids, created_at}`, with `ticket_ids` in ticket issue order. `order` is the order object after the refund. Refund idempotency works like orders (decision 42): keys are per user and shared with order creation, the fingerprint is `refund|order_id|sorted unique ticket ids`, a replay returns the stored 201 body (never `already_refunded`), and a failure does not use up the key.
75. **Refund effects:** the tickets become `void`, record `refunded_cents` (decision 87) and get the refund's id; their units go back to inventory and are offered to the waitlist in the same transaction; one `refund` ledger entry for the sum of the tickets' `refunded_cents` (0 for free tickets, PLAN §5.10); `order.refunded` fires with `{order, refund}`. The order becomes `refunded` when every ticket is void, else `partially_refunded`.
76. **Ledger entry shape:** `{id, order_id, event_id, refund_id, type, amount_cents, created_at}`, oldest first. `refund_id` is null for payments. `summary` is `{gross_cents, refunded_cents, net_cents}` over every entry the caller may see (the whole org for owners), whatever the page or cursor.
77. **Lead ledger:** a lead sees entries whose order's event is led by them *now* (the event's current team, the lead's current lead memberships), and `summary` covers exactly those entries. Staff who lead nothing get 403 (decision 61). No-team events never appear (decision 69).
78. **Waitlist position:** `{position}` is an integer, 1 for the first in line; positions are recomputed on every read (`1 + entries that joined earlier`).
79. **Waitlist join check order:** 401 > event not published (draft, cancelled, unknown) 404 > ticket type not in that event 404 > event started 409 `sales_closed` > `already_on_waitlist` > `not_sold_out`. The ticket type's sales window is not checked, only the event start (PLAN §5.13). Join takes the ticket type lock, so a join cannot race a release.
80. **Waitlist leave and `/me`:** the event must be published and the ticket type must be in it (404), then the caller must be on the list (404). Leaving after the event started is allowed. Leave returns 204 with no body.
81. **Promotion:** every inventory release (order cancel, expiry, refund, and a `quantity` increase) offers the freed units to the waitlist under the same ticket type lock, first in line first, one unit per person. The promoted user gets a 1-ticket order at the current price with no idempotency key: `pending` with `expires_at = now() + ORDER_HOLD_SECONDS`, or `paid` with its ticket issued when the price is 0 (then `order.paid` fires too). `waitlist.promoted` fires with `{order}`. Nobody is promoted once the event has started or if it is not published. A promoted order that expires or is cancelled releases its unit, which promotes the next person.
82. **Event cancellation:** check order 404 > staff 403 > `event_cancelled` 409; any body is ignored. One transaction under the exclusive event lock: status `cancelled`, waitlist cleared, pending orders `cancelled`, every non-void ticket (checked-in included) `void`, then for each order whose voided tickets cost more than 0: one `refunds` row, one `refund` ledger entry and one `order.refunded` webhook. Every `paid` or `partially_refunded` order of the event becomes `refunded` (all its tickets are now void), including free orders, which get no refund row and no ledger entry. Complimentary tickets are voided silently. Counters drop to zero. `event.cancelled` fires last with `{event}`. Expired and cancelled orders are untouched. Returns `200 {event}`.
83. **Check-in:** body exactly `{code}`, a string of 1 to 200 characters. Check order: event 404 > role 403 > body 400 > unknown code or a ticket of another event 404 > `already_checked_in` > `ticket_void`. Success is `200 {ticket}` (with `code`, status `checked_in` and `checked_in_at`). `ticket.checked_in` fires with `{ticket}` without `code`. Complimentary tickets can be checked in. On a cancelled event every ticket is void, so check-in gives `ticket_void`; the spec's `event_cancelled` list does not cover check-in.

## Addendum A open items (decided at P3)

84. **Org order list:** `GET /orgs/{orgId}/orders` is strictly filtered by visibility: staff in teams see only orders for events they cover, even orders they placed themselves. Buyers always see their own orders through `GET /me/orders` and `GET /orders/{id}` (rule 9).
85. **`team_id: ""`** on event create or PATCH is 404, like any malformed id (decision 54). It is not "no team"; only `null` is.
86. **Body shape, then team, then field semantics** (revised after the final review; originally all body 400s came first): on event create and PATCH, a body that can't be evaluated (not JSON, wrong types, unknown, missing or null-where-forbidden fields, length bounds) is 400 first. Then an unknown or another org's `team_id` is 404, then a team the caller may not use is 403, and only then are the field semantics checked (unknown time zone, local time format or impossible date, DST gap `invalid_local_time`, `ends_at` not after `starts_at`), each 400. This is the spec's literal 404 > 403 > 400 order for everything that can be evaluated. A staff member who sends a team they don't cover with an unknown time zone gets 403; with a non-string title, 400.

## Preparing for Addendum B (decided at P3, B not implemented yet)

87. **`refunded_cents` per ticket** (migration 003): every void ticket stores `refunded_cents`, the amount paid back for it. For now it equals the ticket's `price_cents`; free and complimentary tickets voided by an event cancellation record 0. A DB CHECK enforces `status = 'void'` if and only if `refunded_cents` is set. A refund's `amount_cents` is the sum of its tickets' `refunded_cents`, and `reconcile.sql` checks the ledger's refunded total against the sum of `refunded_cents` over every void ticket, never against recomputed prices (Addendum B's ledger rule).
88. **Refund 400 before 409:** the P3 instruction listed `invalid_order_state` before the "ticket of another order" 400. The spec's global priority (401 > 404 > 403 > 400 > 409) wins, so decision 73 stands: the 400 comes first, then `invalid_order_state`, `already_refunded`, `ticket_checked_in`. The two orders differ only when one request has both problems.

## Plan conflicts (Addendum B)

| # | Plan said | We do | Why |
|---|---|---|---|
| P-9 | Addenda go in the buffer after P5 (PLAN §3) | Phase PB (Addendum B) runs now, in 4 slices (fees and tax, promo codes, transfers, seats), each with its own gate and commit. Plan: `docs/plans/PB.md` | Codex builds P4 in parallel; finished slices are safe if time runs out. |
| P-10 | Lock order: key > org > event > orders > tickets > ticket types > waitlist > inserts (CLAUDE.md rule 5) | Same order, with **seats** after ticket types (taken only while their ticket type is locked) and **promo codes** (id asc) after seats, before waitlist. A transfer takes event FOR SHARE, then the ticket | Releasing an order already holds ticket type locks when it gives a redemption back, so promo rows must come after ticket types or create and release could deadlock. |

## Fees and tax (Addendum B, PB1)

89. **Ticket `price_cents`** stays on ticket objects and now means the price paid for that ticket (after any promo discount); it always equals the new `price_paid_cents`. Tickets also carry `fee_cents`, `tax_cents` and `refunded_cents` (null unless the ticket is void).
90. **Order shape additions:** `subtotal_cents`, `discount_cents`, `fees_cents`, `tax_cents` next to `total_cents`. Each item gains `unit_discount_cents`, `unit_fee_cents` and `unit_tax_cents` (per ticket); `unit_price_cents` stays the ticket type's price before discount. Every ticket in one item has the same values, so the order sums are `quantity x unit value` summed over items.
91. **Prices are fixed at order creation**, on the order's items, read from the locked ticket type rows and the event's tax rate at that moment. Tickets copy them when issued (at pay, or at once for a free order). A later price, fee or tax rate change never touches an existing order, pending ones included.
92. **Waitlist promotions** are priced at the ticket type's current price and fee and the event's current tax rate, with no promo code. The promoted order is `paid` at once only when its total (price + fee + tax) is 0.
93. **Ledger `summary.fees_cents` / `tax_cents`:** fees and tax of every order that was ever paid, minus the fee and tax parts paid back (refunds pay back tax, event cancellations pay back fee and tax). They use the same lead scope as the rest of `summary`.

## Promo codes (Addendum B, PB2)

94. **Promo code shape:** `{"promo_code": {id, event_id, code, discount_type, discount_value, max_redemptions, redemptions, ticket_type_ids, starts_at, ends_at, active, created_at}}`. `code` is upper case. `ticket_type_ids` is `[]` when the code covers every ticket type, else the ids in ticket type creation order. `max_redemptions`, `starts_at` and `ends_at` may be null. The list route returns the same objects flat, oldest first, paginated.
95. **Promo route check order:** org 404 > event not visible 404 > promo not in that event 404 (PATCH) > role 403 (create and PATCH need owner or staff with write access, list needs view access; teams apply as for events) > body 400 > `event_cancelled` 409 (create and PATCH on a cancelled event; the list still works) > `promo_code_taken` / `max_redemptions_below_used` 409.
96. **Promo create body:** `code` a string matching `^[A-Za-z0-9-]{4,32}$`; `discount_type` `percent` or `amount`; `discount_value` an integer, 1-100 for percent, at least 1 for amount; `max_redemptions` an integer >= 1 or null; `ticket_type_ids` a list of strings (no count cap; the body cap bounds it), where a malformed id, an unknown one or another event's ticket type is 400 and duplicates are collapsed; `starts_at`/`ends_at` UTC timestamps like sales windows (no offset means UTC), nullable, and `ends_at` must be after `starts_at` when both are set (400); `active` a boolean, default true. Unknown fields are 400. `promo_code_taken` compares codes ignoring case.
97. **Promo PATCH:** only `max_redemptions` (null means unlimited), `ends_at` (null clears it; must stay after `starts_at`) and `active`. Any other field, including the other create fields, is 400. `{}` is a 200 no-op. Lowering `max_redemptions` to exactly `redemptions` is allowed; below it is 409 `max_redemptions_below_used`.
98. **Promo window:** a code works from `starts_at` (inclusive) until `ends_at` (exclusive), judged by the database clock when the order is created.
99. **`promo_code` on an order:** optional; `null` means no code; a non-string is 400 `validation_error`; any string is matched ignoring case, and a string that can't be a code (wrong characters or length) is 400 `invalid_promo_code` like an unknown one. Check order: body 400s > ticket type 400s > `max_per_order_exceeded` > `invalid_promo_code` > `idempotency_conflict` > `sales_closed` > `sold_out` > `promo_code_already_used` > `promo_code_exhausted`.
100. **"Applies to a ticket type"** means the order has a line for an eligible ticket type, even if the discount on it works out to 0 (for example a price-0 ticket type).
101. **Redemptions:** counted when the order is created (including free orders, which are paid at once). Released when the pending order expires, is cancelled by the buyer, or is cancelled by an event cancellation. Never released by a refund. `promo_code_already_used` applies while the user has an order with that code that is pending or was paid (paid, partially refunded or refunded).
102. **Idempotency:** the fingerprint includes the code in upper case, so `abc1` and `ABC1` are the same body; a different code, or a code where there was none (or the reverse), is `idempotency_conflict`. A replay returns the stored response and redeems nothing.
103. **Order shape addition:** `promo_code`, the upper-case code used by the order, or null. Waitlist promotions never carry one.
104. **Regex anchors:** every input regex uses `\A...\Z`, never `^...$`, because Python's `$` also matches before a final newline (`"ABCD\n"` would pass). Found by the PB2 tests.
105. **Promo PATCH `{}`** is a no-op that still checks the event: on a cancelled event it is 409 `event_cancelled`, like event PATCH.

## Transfers (Addendum B, PB3)

106. **Holder-only ticket routes:** the holder of a ticket is the authenticated user whose email equals its `holder_email` (both stored lowercased). `GET /api/tickets/{id}` and `POST /api/tickets/{id}/transfer` are 404 for everyone else, org owners and staff included (they use check-in and the attendee routes), and for the buyer once the ticket has been passed on. A malformed id is 404.
107. **Transfer check order:** 401 > not the holder 404 > body 400 (exactly `{to_email}`; a valid email of at most 254 characters, trimmed and lowercased; equal to the current holder's email is 400) > holder re-checked under the ticket lock (404, so of two simultaneous transfers the loser gets 404) > `ticket_void` > `ticket_checked_in` > `transfer_closed` (the event is not published, or has started, by the DB clock) > `transfer_limit_reached` (already transferred 3 times).
108. **Transfer effects:** `holder_email` becomes `to_email`; `holder_name` becomes the name of the account with that email if one exists, else null; a new `code` (192 random bits) replaces the old one, which stops working at once; `transfer_count` goes up by 1. The ticket keeps its `id`, `order_id`, seat and prices. The response is `200 {ticket}` with the new code. Ticket objects gain `transfer_count` (0 for a ticket never transferred).
109. **Complimentary tickets** (CSV import) can be transferred like any other.
110. **Who sees a code:** the current holder (`GET /tickets/{id}`, `/me/tickets`, and their own orders) and org members who can see the event (order detail, check-in, attendees). On `GET /orders/{id}` and `GET /me/orders`, a buyer who is not such an org member gets every ticket of the order, but tickets held by someone else come without the `code` key; their `holder_email` is shown.
111. **`GET /me/orders` items** gain `tickets`: the order's tickets in issue order (`[]` for an order that was never paid), with codes hidden as in decision 110. `/me/orders` is always the buyer's view, even for a buyer who is also an org member (they see every code on `GET /orders/{id}`).
112. **`ticket.transferred` webhook:** `data` is `{ticket, from_email, to_email}`, where `ticket` is the ticket after the transfer without `code`. It fires once per successful transfer and follows the lead filtering of Addendum A through the ticket's event.
113. **Idempotency replays** return the stored response, which may hold a ticket code that has since been replaced by a transfer; the old code no longer works anywhere.
114. **Refunds of transferred tickets** are unchanged: they are issued on the buyer's order, the amount goes back to the buyer, and the ticket becomes `void` for its current holder.

## Reserved seats (Addendum B, PB4)

115. **Seated ticket type create:** exactly one of `seats` and `quantity` (both or neither is 400). `seats` is a list of 1 to 5,000 strings matching `^[A-Za-z0-9-]{1,10}$`. Labels must be unique ignoring case (`a1` and `A1` together is 400), because orders match them ignoring case. `quantity` becomes the number of seats. Responses keep each label as created.
116. **Ticket type shape addition:** `seated` (boolean). For a seated type, `remaining` is the number of `available` seats, which always equals `quantity - sold - held`.
117. **Seated PATCH:** sending `quantity` for a seated ticket type is 400, even with the current value. `seats` is never a PATCH field (400 as an unknown field, for seated and unseated types alike). Other fields (name, price, fee, `max_per_order`, sales window) can change.
118. **Seat map:** `GET /api/events/{eventId}/ticket-types/{ttId}/seats` is public (the Authorization header is ignored). It needs a published event and a ticket type of that event (else 404). An unseated ticket type is 404 (it has no seat map). It returns a paginated list of `{label, status}` in creation order, where `status` is `available`, `held` (in a pending order) or `sold`.
119. **Order lines:** each line is exactly `{ticket_type_id, quantity}` or `{ticket_type_id, seats}`. Both or neither is 400. `seats` is a list of 1 to 1,000 strings. Lines for the same seated type are merged and their seats concatenated. Each of these is 400 `validation_error`: `quantity` for a seated type, `seats` for an unseated one, an unknown label, or the same seat twice (ignoring case, across merged lines too). `max_per_order` counts seats. These 400s come before `max_per_order_exceeded`.
120. **Seat 409s:** `sold_out` for unseated lines is checked first, then `seat_unavailable` for any requested seat that is held or sold. Both leave nothing held (the whole request rolls back, including its idempotency key).
121. **Idempotency:** seated lines are fingerprinted as their sorted upper-case labels, so seat order, label case and line splitting don't make a body different.
122. **Order item shape addition:** `seats`, the labels of the seats the order bought (as created, in seat creation order), or `null` for an unseated ticket type. It never changes after the order is created. Each ticket gains `seat` (its label, or `null`).
123. **Freed seats:** a seat freed by a refund, an expiry or a cancellation becomes `available`, unless someone is on the waitlist. In that case the first person in line gets a pending order for the freed seat (the lowest-in-creation-order available seat), or a paid order with its ticket if that seat's total is 0. Event cancellation makes every seat of the event `available` (nothing can be bought anyway).

124. **PB4 test contract updates:** existing exact shape helpers gain seated, item seats and ticket seat per Addendum B; unseated item literals gain seats: null. All prior behavioral assertions remain. Attendee/CSV route implementation remains P4, as the PB plan merge items specify. ST1-ST9 rows were already present in PLAN §8 at handoff.
## P3/P4 branch integration
- Merge preserves all entries from both branches in serializers, decisions, plan and harness log. Orders, refunds, waitlist, inventory and check-in are exactly origin/master's versions at merge time.
- Addendum B remains Claude's work on master; this branch validates the merged P3/P4 contract and adds focused F7 refund-delivery coverage only.


## P4 + Addendum B merge
125. **Merge preservation:** retain both branches' serializer functions, decisions, traceability and harness history; master retains orders, refunds, waitlist, inventory, check-in, promos, transfers and seat code. No duplicate numbered decisions required renumbering. Compose keeps `${APP_PORT:-8080}:8080`.
126. **Transfer subscriptions:** webhook create accepts all six known event types, including all six in one subscription. The existing transfer service emits `{ticket without code, from_email, to_email}` through `emit(event_id=...)`, preserving transactional lead filtering.
127. **Seated CSV rows:** report each seated ticket type row in `errors`, preserving valid unseated rows. Complimentary tickets explicitly store zero price, fee and tax and null seat; all capacity changes continue through `inventory.reserve` under the event/type locks.
128. **Attendee/export integration:** select shared `orders.service.TICKET_COLUMNS` for attendee tickets and export; both show the current holder. CSV adds `seat` after `ticket_type`, retaining safe-cell escaping and excluding codes. Existing P4 six-column test assertions are extended to seven columns only because Addendum B changes that contract; all safety assertions remain.

129. **Callback URL log privacy:** HTTPX informational request logging is suppressed in webhook delivery because its full URLs can contain query credentials. The sender continues to discard exception text and never logs payloads, headers or signing secrets. A transfer-delivery regression asserts a callback token never reaches app logs.

## Final review fixes
130. **`max_per_order` on the locked row:** checkout checks `max_per_order` twice: unlocked (step 5, the usual 400) and again on the ticket type rows it locked (step 10), before pricing or reserving. A catalog edit that commits while checkout waits on the lock is judged by its new limit, so an order never mixes the old limit with the new price. The locked re-check is still 400 `max_per_order_exceeded`; it can come after `sales_closed` for an event that started, which only matters when one request races both.
131. **Promo integer storage:** `discount_value`, `max_redemptions` and `redemptions` are bigint (migration 011). Addendum B sets no upper bound on an amount discount or a redemption limit, so the only cap is the bigint range; a larger number is 400 `validation_error` rather than a database error. The applied amount discount is still `min(discount_value, price_cents)`. `tests/contract/test_promo_codes.py` asserted the old 100,000,000-cent cap, which contradicts B; it now asserts that value is accepted and only out-of-storage values are 400.
132. **Order `promo_code` length:** any string up to the 1 MiB JSON body cap reaches the shared `invalid_promo_code` classifier (decision 99); the old 200-character schema cap turned long codes into `validation_error`.
133. **CSV field size:** the import parser accepts a field up to the 1 MiB file cap (Python's default is 131,072 characters), so an over-long name fails only its row (`errors[].row`) and the valid rows still import.
134. **Timestamp years below 1000:** output timestamps use `isoformat` at seconds precision plus `Z`, which always writes a four-digit year (`0999-01-01T10:00:00Z`); glibc `strftime("%Y")` wrote `999`.
135. **`reconcile.sql` arithmetic:** item quantities are cast to bigint before every multiplication (and complimentary ticket prices before their sum), so a valid high-value order such as 22 units at 100,000,000 cents can't overflow `integer` and abort the audit.
136. **Docker env test isolation:** `test_env_override` snapshots every compose passthrough variable from the running app container (`ORDER_HOLD_SECONDS`, `WEBHOOK_RETRY_BASE_SECONDS`, `WEBHOOK_ALLOWED_HOSTS`, `WEB_CONCURRENCY`, `ENABLE_DOCS`) and recreates the app with exactly those values in teardown. It now checks the compose defaults on a container started with a clean environment, instead of assuming the running one has them. Restoring an empty allowlist had broken the webhook receiver tests that ran after it.

## P5 measurements
137. **Opt-in OpenAPI for real fuzzing:** the requested `/openapi.json` returned 404 with `ENABLE_DOCS=1`, and `/api/openapi.json` contained zero operations. Both URLs now expose the fixed route list and existing input models only when docs are enabled. Schema metadata does not participate in dispatch or validation: handlers still receive the raw Request, preserve error priority, and serialize responses centrally. The default configuration still exposes neither schema URL.
138. **Performance workload:** seed through the HTTP API, not direct counter/ledger writes: 100 published future events, 50 paid two-ticket orders per event, giving exactly 10,000 tickets and 5,000 payment entries. Verify counts by walking API pages before timing. Use 50 persistent clients, equal round-robin admissions across all seven routes, a 5-second warmup and a 60-second admission window plus drain. Use default list limits per SPEC, varied resource IDs and cursor pages, fresh idempotency keys and positive-price pending order creation. Report nearest-rank percentiles including failures and full response parsing; keep credentials only in a private temporary manifest outside the repo.
139. **Measurement scope and unknown history:** record actual tool versions, commands, sample counts, errors and machine resources alongside measurements. A zero-finding scan is scoped evidence, not an exhaustive audit. Historical token usage/cost and Addendum B's arrival time cannot be recovered from nonexistent telemetry; do not invent numbers to fill those historical gaps. P6's separate ship gate is not implied by passing P5.
140. **O7 race synchronization, not permission changes:** the baseline suite observed mutual demotions returning 200/403 while retaining one owner. A client-side send barrier does not guarantee both calls pass authorization before either commits; a caller already demoted to staff must receive 403 under the spec's priority rule. Fence the org row in the test and require both authorized requests to be observed waiting on that lock before releasing it. Keep the original exact 200/409 `last_owner` and sole-owner assertions. This fixes the test's precondition to exercise the spec's "at the same moment" case without weakening staff permissions or accepting a different outcome for truly overlapping authorized calls.

## Harness CI, hooks and traceability
141. **Runner-only Docker:** push CI scans history with pinned gitleaks 8.30.1 and `app/` with isolated Semgrep 1.188.0 (`--config auto`, failing on findings), then builds Compose and runs pytest with webhook host access, Docker lifecycle tests and docs enabled. The opposite-mode direct docs check can skip; the lifecycle test covers both modes. Reconciliation fails on SQL errors or any returned row. No Docker command is run locally for this task, and neither `app/` nor `tests/` is changed.
142. **Hook scope:** native Claude Code edit tools reject spec/addenda paths after lexical normalization and symlink resolution. This is native-tool enforcement, not a shell sandbox. Stop runs five existing, HTTP-only smoke tests against an already-running server without invoking Docker; test failure or timeout blocks Stop once, with the documented recursion guard.
143. **Traceability evidence:** parse all four-column rule matrices in PLAN, aggregate every parametrized pytest JUnit case, and map historical P4 aliases explicitly. Missing/skipped cases count as fail/not demonstrated, never pass. The two tool-only rules cannot be certified from pytest XML and remain explicitly not evaluated; their measured evidence remains in the P5 measurements and CI scanner artifacts. The committed report identifies its source CI run/commit; subsequent runs publish their own report as an artifact.
