# Gatehouse API index

Every route below is registered from the `ROUTES` lists in `app/*/routes.py` (collected in `app/main.py`) and served under `/api`. There are **57 routes**: 56 feature routes plus `GET /api/health`. The full contract is in [`SPEC.md`](SPEC.md) and the addenda ([A](addenda/A.md), [B](addenda/B.md)); this page is the index, and judgment calls are in [`../DECISIONS.md`](../DECISIONS.md).

## Conventions

| Topic | Rule | Source |
|---|---|---|
| Error body | Every non-2xx is `{"error": {"code", "message"}}`. Codes come only from `app/core/errors.py`. | `app/core/errors.py` |
| Error priority | 401, then 404, then 403, then 400 (413 is raised at the parse step), then 409. 402 `payment_declined` comes last on pay. | `app/core/http.py` docstring |
| Cross-tenant | Another tenant's resource is 404, never 403. A malformed id in a path is 404. | decisions 6, 22 |
| Pagination | Every list takes `?limit=` (default 50, above 100 is clamped to 100, below 1 is 400) and `?cursor=`. It returns `{"items": [...], "next_cursor": ...}`, oldest first. Cursors are HMAC-signed; a cursor the server did not issue is 400. | `app/core/pagination.py`, decisions 35, 36 |
| Idempotency | Order create and refund need an `Idempotency-Key` header (1 to 255 printable ASCII). Keys are per user and shared by both routes. Only a 201 is stored. | decisions 42, 74 |
| Public routes | Never read the `Authorization` header, so an invalid token is not a 401 there. | decision 31 |
| Bodies | JSON, strict types, unknown fields are 400. JSON bodies over 1 MiB are 413. | decisions 4, 5 |
| Money, time | Integer cents. Timestamps are `YYYY-MM-DDTHH:MM:SSZ`. | `app/core/timeutil.py` |
| Unexpected errors | `500 internal_error`. It is not in the spec table; it exists only as the generic body (decision 3). It is left out of the columns below. | `app/core/errors.py` |

"Authenticated" means any valid bearer token. "Member" means owner or staff of the org in the path; non-members get 404. Staff who belong to teams are further limited to events they **cover** (Addendum A), and an event they cannot see is 404 on every route that takes the event or something inside it. "Lead" means a user holding the `lead` role in at least one team.

In the error columns, every route that takes a bearer token can also return `401 unauthenticated`, and every route with a JSON body can also return `413 payload_too_large`. Both are listed once here instead of on each row. Routes with a list response can also return `400 validation_error` for a bad `limit` or `cursor`.

## Health and auth

| Method | Path | Who | Success | Errors (besides the 401 and 413 noted above) |
|---|---|---|---|---|
| GET | `/api/health` | Anyone | `200 {status}` | none |
| POST | `/api/auth/register` | Anyone | `201 {user, token}` | 400 `validation_error`; 409 `email_taken` |
| POST | `/api/auth/login` | Anyone | `200 {user, token}` | 400 `validation_error`; 401 `unauthenticated` (same message for unknown email and wrong password); 429 `rate_limited` |
| POST | `/api/auth/logout` | Authenticated | `204` | none |
| GET | `/api/me` | Authenticated | `200 {user}` | none |

## Orgs and members

| Method | Path | Who | Success | Errors |
|---|---|---|---|---|
| POST | `/api/orgs` | Authenticated | `201 {org}` | 400 `validation_error`; 409 `slug_taken` |
| GET | `/api/orgs` | Authenticated | `200` list of orgs with the caller's `role` | 400 |
| GET | `/api/orgs/{org_id}` | Member | `200 {org}` | 404 `not_found` |
| GET | `/api/orgs/{org_id}/members` | Member | `200` list of `{user, role}` | 404 |
| POST | `/api/orgs/{org_id}/members` | Owner | `201 {user, role}` | 404 (org, or unknown email); 403 `forbidden`; 400; 409 `already_member` |
| PATCH | `/api/orgs/{org_id}/members/{user_id}` | Owner | `200 {user, role}` | 404 (org, or target not a member); 403; 400; 409 `last_owner` |
| DELETE | `/api/orgs/{org_id}/members/{user_id}` | Owner | `204` | 404; 403; 409 `last_owner` |

## Teams (Addendum A)

| Method | Path | Who | Success | Errors |
|---|---|---|---|---|
| POST | `/api/orgs/{org_id}/teams` | Owner for a root team; a lead of the parent or of one of its ancestors for a child team | `201 {team}` | 404 (org, parent); 403; 400 `validation_error`, `team_too_deep` |
| GET | `/api/orgs/{org_id}/teams` | Member | `200` list of teams | 404 |
| PATCH | `/api/orgs/{org_id}/teams/{team_id}` | Owner | `200 {team}` | 404 (org, team, new parent); 403; 400 `validation_error`, `team_cycle`, `team_too_deep` |
| DELETE | `/api/orgs/{org_id}/teams/{team_id}` | Owner | `204` | 404; 403; 409 `team_not_empty` |
| GET | `/api/orgs/{org_id}/teams/{team_id}/members` | Member | `200` list of `{user, role}` | 404 |
| POST | `/api/orgs/{org_id}/teams/{team_id}/members` | Owner anywhere; a lead inside their subtree | `201 {team_id, user, role}` | 404 (org, team, user not an org member); 403; 400; 409 `already_member` |
| DELETE | `/api/orgs/{org_id}/teams/{team_id}/members/{user_id}` | Owner anywhere; a lead inside their subtree (never a user's last team) | `204` | 404 (including user not in the team); 403 |

## Events and ticket types

| Method | Path | Who | Success | Errors |
|---|---|---|---|---|
| POST | `/api/orgs/{org_id}/events` | Owner, staff (staff in teams: no team, or a team they cover) | `201 {event}` | 404 (org, `team_id`); 403; 400 `validation_error`, `invalid_local_time` |
| GET | `/api/orgs/{org_id}/events` | Member (filtered by visibility) | `200` list of events, all statuses | 404 |
| GET | `/api/orgs/{org_id}/events/{event_id}` | Member who covers the event | `200 {event, ticket_types}` | 404 |
| PATCH | `/api/orgs/{org_id}/events/{event_id}` | Owner, staff; moving `team_id` needs the owner, or a lead of both teams | `200 {event}` | 404; 403; 400 `validation_error`, `invalid_local_time`; 409 `event_cancelled` |
| POST | `/api/orgs/{org_id}/events/{event_id}/publish` | Owner, staff | `200 {event}` | 404; 403; 409 `no_ticket_types`, `event_cancelled` |
| POST | `/api/orgs/{org_id}/events/{event_id}/cancel` | Owner | `200 {event}` | 404; 403; 409 `event_cancelled` |
| POST | `/api/orgs/{org_id}/events/{event_id}/ticket-types` | Owner, staff | `201 {ticket_type}` | 404; 403; 400 `validation_error`; 409 `event_cancelled` |
| PATCH | `/api/orgs/{org_id}/events/{event_id}/ticket-types/{tt_id}` | Owner, staff | `200 {ticket_type}` | 404; 403; 400; 409 `event_cancelled`, `quantity_below_sold` |
| GET | `/api/events` | Anyone (published events only; `?org=slug`) | `200` list | 400 |
| GET | `/api/events/{event_id}` | Anyone | `200 {event, ticket_types}` | 404 (draft, cancelled or unknown) |
| GET | `/api/events/{event_id}/ticket-types/{tt_id}/seats` | Anyone (published event, seated ticket type) | `200` list of `{label, status}` | 404 (including an unseated ticket type); 400 |

## Promo codes (Addendum B)

| Method | Path | Who | Success | Errors |
|---|---|---|---|---|
| POST | `/api/orgs/{org_id}/events/{event_id}/promo-codes` | Owner, staff (event visible) | `201 {promo_code}` | 404; 403; 400 `validation_error`; 409 `event_cancelled`, `promo_code_taken` |
| GET | `/api/orgs/{org_id}/events/{event_id}/promo-codes` | Owner, staff (event visible) | `200` list | 404; 400 |
| PATCH | `/api/orgs/{org_id}/events/{event_id}/promo-codes/{promo_id}` | Owner, staff (event visible) | `200 {promo_code}` | 404 (org, event, promo); 403; 400; 409 `event_cancelled`, `max_redemptions_below_used` |

## Orders, tickets and the waitlist

| Method | Path | Who | Success | Errors |
|---|---|---|---|---|
| POST | `/api/events/{event_id}/orders` | Authenticated | `201 {order, tickets}` (a replay returns the stored 201) | 404 (event not published); 400 `validation_error`, `max_per_order_exceeded`, `invalid_promo_code`; 409 `idempotency_conflict`, `sales_closed`, `sold_out`, `seat_unavailable`, `promo_code_already_used`, `promo_code_exhausted` |
| GET | `/api/orders/{order_id}` | The buyer, or a member who covers the order's event | `200 {order, tickets}` (codes of tickets held by someone else are omitted for a buyer who is not such a member) | 404 |
| POST | `/api/orders/{order_id}/pay` | The buyer only (a member who is not the buyer gets 403) | `200 {order, tickets}` | 404; 403; 400 `validation_error`, `invalid_card`; 409 `invalid_order_state`; 402 `payment_declined` |
| POST | `/api/orders/{order_id}/cancel` | The buyer only | `200 {order}` | 404; 403; 409 `invalid_order_state` |
| GET | `/api/me/orders` | Authenticated | `200` list of the caller's orders, each with `tickets` | 400 |
| GET | `/api/me/tickets` | Authenticated | `200` list of tickets whose holder is the caller | 400 |
| GET | `/api/orgs/{org_id}/orders` | Owner, staff (filtered by visibility) | `200` list | 404; 400 |
| GET | `/api/tickets/{ticket_id}` | The current holder only (everyone else, org members included, gets 404) | `200 {ticket}` | 404 |
| POST | `/api/tickets/{ticket_id}/transfer` | The current holder only | `200 {ticket}` | 404 (not the holder, including losing a race); 400 `validation_error`; 409 `ticket_void`, `ticket_checked_in`, `transfer_closed`, `transfer_limit_reached` |
| POST | `/api/events/{event_id}/ticket-types/{tt_id}/waitlist` | Authenticated | `201 {position}` | 404; 409 `sales_closed`, `already_on_waitlist`, `not_sold_out` |
| DELETE | `/api/events/{event_id}/ticket-types/{tt_id}/waitlist` | Authenticated | `204` | 404 (event, ticket type, or not on the list) |
| GET | `/api/events/{event_id}/ticket-types/{tt_id}/waitlist/me` | Authenticated | `200 {position}` | 404 |

## Refunds and ledger

| Method | Path | Who | Success | Errors |
|---|---|---|---|---|
| POST | `/api/orgs/{org_id}/orders/{order_id}/refunds` | Owner, or a lead of the order's event | `201 {refund, order}` (needs `Idempotency-Key`) | 404; 403; 400 `validation_error` (including a ticket of another order); 409 `idempotency_conflict`, `invalid_order_state`, `already_refunded`, `ticket_checked_in` |
| GET | `/api/orgs/{org_id}/ledger` | Owner (whole org), or a lead (only events they lead, summary included) | `200 {items, next_cursor, summary}` | 404; 403; 400 |

## Check-in, attendees, CSV and covers

| Method | Path | Who | Success | Errors |
|---|---|---|---|---|
| POST | `/api/orgs/{org_id}/events/{event_id}/check-in` | Owner, staff (event visible) | `200 {ticket}` | 404 (including unknown code); 403; 400; 409 `already_checked_in`, `ticket_void` |
| GET | `/api/orgs/{org_id}/events/{event_id}/attendees` | Owner, staff (event visible); `?q=` | `200` list of tickets | 404; 403; 400 |
| POST | `/api/orgs/{org_id}/events/{event_id}/attendees/import` | Owner, staff (event visible); multipart `file` | `200 {imported, errors}` | 404; 403; 400 `validation_error`; 413 (file over 1,048,576 bytes or over 1,000 rows); 409 `sold_out`, `event_cancelled` |
| GET | `/api/orgs/{org_id}/events/{event_id}/attendees.csv` | Owner, staff (event visible) | `200 text/csv` | 404; 403 |
| PUT | `/api/orgs/{org_id}/events/{event_id}/cover` | Owner, staff (event visible); multipart `file` | `200 {cover_url}` | 404; 403; 400 `validation_error`, `unsupported_media_type`; 413 (over 5,242,880 bytes); 409 `event_cancelled` |
| GET | `/api/events/{event_id}/cover` | Anyone (published events with a cover) | `200` image bytes | 404 |

## Webhooks

| Method | Path | Who | Success | Errors |
|---|---|---|---|---|
| POST | `/api/orgs/{org_id}/webhooks` | Owner, or a lead (the webhook then belongs to that lead) | `201 {webhook, secret}`; the secret is shown only here | 404; 403; 400 `validation_error` (scheme, SSRF target, unknown event type) |
| GET | `/api/orgs/{org_id}/webhooks` | Owner (all), lead (own); no secrets | `200` list | 404; 403; 400 |
| DELETE | `/api/orgs/{org_id}/webhooks/{webhook_id}` | Owner, or the lead who owns it (another lead's webhook is 404) | `204` | 404; 403 |
| GET | `/api/orgs/{org_id}/webhooks/{webhook_id}/deliveries` | Owner, or the lead who owns it | `200` list of attempts with `status_code` and `created_at` | 404; 403; 400 |

Webhook event types accepted in `events`: `order.paid`, `order.refunded`, `ticket.checked_in`, `waitlist.promoted`, `event.cancelled`, `ticket.transferred` (`EVENT_TYPES` in `app/webhooks/outbox.py`).

## Where the details are

- Status and priority of each handler: the docstring at the top of each `app/*/routes.py`.
- Response shapes: only `app/serializers.py`.
- Check order inside a route when several problems apply: the numbered decisions in [`../DECISIONS.md`](../DECISIONS.md) (for example 73 for refunds, 99 for order promo codes, 107 for transfers).
- Which test covers which route's priority and tenancy: the `test_error_priority_matrix*` and `test_cross_tenant_404_matrix*` tests listed in [`TESTING.md`](TESTING.md).
