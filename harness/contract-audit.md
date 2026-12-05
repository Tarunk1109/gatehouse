# Contract audit

Dec 5, 2026. Static, read-only audit of `app/` against `docs/SPEC.md`, `docs/addenda/A.md` and `docs/addenda/B.md`.
Nothing was run: no Docker, no tests. No code was edited. Every verdict below comes from reading the route, its service and `app/serializers.py`.

**Result:** 57 endpoints checked (44 in SPEC, 7 in Addendum A, 6 in Addendum B). All 57 have a route with the right method and path. **1 MISMATCH**, 56 OK. Nine of the OK rows rest on a judgment call that a hidden test could read the other way; they are listed in section 2.

Checked per endpoint: method and path, success status, wrapper keys, `{items, next_cursor}` on lists, field names, and every error code the spec names for the route.

## 1. Mismatches

| Endpoint | Spec says | Code does | Verdict |
| :---- | :---- | :---- | :---- |
| `POST /api/tickets/{ticketId}/transfer` | `200 {ticket}`. B "Who sees the code": after a transfer **only the new holder and the org's owners and staff** may see the new code. | `app/transfers/routes.py:29` returns `{"ticket": serializers.ticket(updated)}`. `serializers.ticket` always includes `code`, so the caller, who is now the previous holder, receives the new code in the response. DECISIONS 108 records this as intended ("The response is `200 {ticket}` with the new code"), which contradicts B. Status, wrapper, 404 for non-holders, 400 for a bad or same `to_email`, and 409 `ticket_void`, `ticket_checked_in`, `transfer_closed`, `transfer_limit_reached` are all correct. | **MISMATCH** |

Why it matters beyond the test suite: a seller can transfer a ticket and still walk in with the new code, so this is also a security finding. The fix is small (serialize the response without `code`, as `ticket_for_viewer` already does for orders), but a hidden test that reads the new code from this response would then break. That trade-off is the builder's call.

## 2. OK, but resting on a judgment call

These rows are marked OK in section 3 because the spec is silent or ambiguous and the choice is logged. Each one names what a differently written hidden test would see.

| # | Endpoint | Choice in the code | What a test could expect instead |
| :---- | :---- | :---- | :---- |
| R1 | `POST /api/auth/login` | 429 once 10 failures are recorded in 60 s, so the 11th attempt is refused even with the right password (`app/auth/service.py:12,46`; CLAUDE.md amendment). | Spec text is "more than 10 failed logins". Read literally, a correct password after exactly 10 failures still logs in, and the 11th wrong attempt is 401, not 429. |
| R2 | `POST .../orders/{orderId}/refunds` | Order state is checked before ticket state (`app/refunds/service.py:84-95`, DECISIONS 73). Refunding the only ticket of an order twice with a new key gives `invalid_order_state`, because the order is already `refunded`. | `already_refunded`, since the ticket is void. Only a partially refunded order reaches `already_refunded` today. |
| R3 | `POST .../members`, `POST .../teams`, `POST .../teams/{teamId}/members`, `POST` and `PATCH .../events` | A 404 for something named in the body (member `email`, `parent_team_id`, team member `user_id`, event `team_id`) comes after the caller's 403 and the body-shape 400 (DECISIONS 21, 55, 59, 86). | Strict "404 before 403 before 400": for example plain staff adding an unknown email gets 403 here, not 404. |
| R4 | `GET .../attendees.csv` | Every cell is quoted, the header row included (`csv.QUOTE_ALL`, `app/attendees/routes.py:94`). | A test that compares the first line as a raw string (`ticket_id,email,...`) fails. Any CSV parser reads it correctly. |
| R5 | `GET /api/me/orders` | Items are flat order objects with an added `tickets` key (DECISIONS 111). | Items shaped `{order, tickets}`, mirroring `GET /api/orders/{orderId}`. |
| R6 | `GET /api/orgs` | Items are flat org fields plus `role` (DECISIONS 18). | Items shaped `{org, role}`, mirroring the member list's `{user, role}`. |
| R7 | Every JSON body | Unknown fields are 400, and an explicit `null` is 400 for most optional fields (for example `max_per_order`, `description`, promo `ticket_type_ids`). The spec allows a 4xx for unexpected fields. | A test that sends a harmless extra field or `null` for an optional field and expects success. |
| R8 | `POST /api/orders/{orderId}/pay` | A missing `card_number` is `validation_error`. Any present value other than the two test cards is `invalid_card` (DECISIONS 44). | `invalid_card` for a missing field too ("any other value"). |
| R9 | `POST /api/events/{eventId}/orders` with `promo_code` | `promo_code_already_used` is checked before `promo_code_exhausted` (`app/promos/service.py:112-117`). | The reverse order, when the same user reuses a code that is also at its limit. |

## 3. Every endpoint

### Runtime contract

| Endpoint | Spec says | Code does | Verdict |
| :---- | :---- | :---- | :---- |
| `GET /api/health` | `200 {"status":"ok"}` | `app/main.py:32` returns exactly that. | OK |
| Error body (all routes) | `{"error": {"code", "message"}}`, codes only from the tables in SPEC, A and B. | `ApiError` refuses any code not in `app/core/errors.py`. Every spec, A and B code is registered under the right status. The one extra is `internal_error` (500). Unknown route and wrong method are `404 not_found`. | OK |
| Pagination (all lists) | `?limit=` default 50, max 100, over 100 clamps, under 1 is 400. Unissued cursor is 400. Body `{items, next_cursor}`, oldest first. | `app/core/pagination.py`: default 50, clamp to 100, 0, negative and non-numeric are 400. Cursors are HMAC-signed, anything else is 400. Every list goes through `Page.result`, ordered by `seq`. | OK |
| Path ids | Opaque strings. | UUIDs. A malformed id is 404 (`ctx.path_id`). | OK |

### Auth, orgs and members

| Endpoint | Spec says | Code does | Verdict |
| :---- | :---- | :---- | :---- |
| `POST /api/auth/register` | `201 {user, token}`. 409 `email_taken` (case-insensitive). Password 10 to 1,024, else 400. | `201 {user, token}`, `user` is `{id, email, name, created_at}`. Email lowercased, `email_taken` on conflict. Password length is 400 `validation_error`. | OK |
| `POST /api/auth/login` | `200 {user, token}`. 401 `unauthenticated`, same message either way. 429 `rate_limited`. | `200 {user, token}`. One 401 message for unknown email and wrong password. 429 per R1. | OK (R1) |
| `POST /api/auth/logout` | `204`. Token then rejected with 401. | `204`, session row deleted. 401 without a valid token. | OK |
| `GET /api/me` | `200 {user}` | `200 {user}` | OK |
| `POST /api/orgs` | `201 {org}`, creator becomes owner. 409 `slug_taken`. Slug `[a-z0-9-]{3,40}`. | `201 {org}`, `org` is `{id, name, slug, created_at}`. Owner membership inserted. `slug_taken` on conflict, bad slug is 400. | OK |
| `GET /api/orgs` | `200` paginated, each with the caller's `role`. | `{items, next_cursor}`, items `{id, name, slug, created_at, role}`. | OK (R6) |
| `GET /api/orgs/{orgId}` | `200 {org}`. Non-member 404. | `200 {org}`. Non-member or unknown org is 404. | OK |
| `GET /api/orgs/{orgId}/members` | `200` paginated `{user, role}`. | `{items, next_cursor}`, items `{user, role}`. | OK |
| `POST /api/orgs/{orgId}/members` | `201 {user, role}`. Owner only. Unknown email 404. 409 `already_member`. | `201 {user, role}`. Staff 403. Unknown email 404, bad `role` 400, then `already_member`. | OK (R3) |
| `PATCH /api/orgs/{orgId}/members/{userId}` | `200 {user, role}`. Non-member target 404. 409 `last_owner`. | `200 {user, role}`. Target 404, staff 403, bad role 400, `last_owner` under the org lock. | OK |
| `DELETE /api/orgs/{orgId}/members/{userId}` | `204`. Non-member target 404. 409 `last_owner`. | `204`. Target 404, staff 403, `last_owner`. Team memberships cascade (A). | OK |

### Events and ticket types

| Endpoint | Spec says | Code does | Verdict |
| :---- | :---- | :---- | :---- |
| `POST /api/orgs/{orgId}/events` | `201 {event}`, status `draft`. Unknown zone 400 `validation_error`. DST gap 400 `invalid_local_time`. End not after start 400. A: `team_id`, unknown team 404, not coverable 403. B: `tax_rate_bps` 0 to 2,500. | `201 {event}`. Event has `starts_at_local`, `ends_at_local`, `starts_at`, `ends_at`, `status`, `team_id`, `tax_rate_bps`, `cover_url`. All four 400 cases, the team 404 and 403, and the tax range are present. | OK (R3) |
| `GET /api/orgs/{orgId}/events` | `200` paginated, all statuses. A: filtered by coverage. | `{items, next_cursor}` of event objects, no status filter, `event_covered` in the WHERE. | OK |
| `GET /api/orgs/{orgId}/events/{eventId}` | `200 {event, ticket_types}`, any status. | `200 {event, ticket_types}`. Uncovered or other-org event is 404. | OK |
| `PATCH /api/orgs/{orgId}/events/{eventId}` | `200 {event}`, only sent fields change. 409 `event_cancelled`. A: team move needs owner or lead of both teams, else 403. | `200 {event}`. Partial update via `model_fields_set`. `event_cancelled` under the event lock. Team move rules in `can_move_team`. | OK (R3) |
| `POST .../events/{eventId}/publish` | `200 {event}`. 409 `no_ticket_types`. Already published is 200. 409 `event_cancelled`. | `200 {event}`. All three cases present. | OK |
| `POST .../events/{eventId}/cancel` | `200 {event}`. Owner only. 409 `event_cancelled`. | `200 {event}`. Staff and leads 403. Second cancel is `event_cancelled`. | OK |
| `POST .../events/{eventId}/ticket-types` | `201 {ticket_type}`. Ranges for `price_cents`, `quantity`, `max_per_order` (default 10). 409 `event_cancelled`. B: `fee_cents`; `seats` or `quantity`, both or neither 400. | `201 {ticket_type}` with `remaining`, `fee_cents`, `seated`, `quantity`. Ranges are 400. `event_cancelled`. Exactly one of `seats` and `quantity`. | OK |
| `PATCH .../ticket-types/{ttId}` | `200 {ticket_type}`. 409 `quantity_below_sold`, `event_cancelled`. B: `seats` or `quantity` on a seated type is 400. | `200 {ticket_type}`. Both 409s. `quantity` on a seated type is 400, `seats` is 400 on any type (unknown field). Ticket type of another event is 404. | OK |
| `GET /api/events` | No auth. `200` paginated, published only. `?org={slug}`, unknown slug gives an empty list. | No auth read. `{items, next_cursor}`, `status = 'published'`. Unknown or malformed slug gives `items: []`. | OK |
| `GET /api/events/{eventId}` | No auth. `200 {event, ticket_types}`. Draft and cancelled 404. B: `fee_cents` and `tax_rate_bps` shown. | `200 {event, ticket_types}`. Anything not published is 404. Both B fields are in the serializers. | OK |

### Orders and payments

| Endpoint | Spec says | Code does | Verdict |
| :---- | :---- | :---- | :---- |
| `POST /api/events/{eventId}/orders` | `201 {order, tickets}`. Not published 404. Foreign ticket type 400 `validation_error`. 400 `max_per_order_exceeded`. 409 `sold_out`, `sales_closed`, `idempotency_conflict`. `Idempotency-Key` required, else 400. Replay returns the original status and body. B: 400 `invalid_promo_code`; 409 `promo_code_exhausted`, `promo_code_already_used`, `seat_unavailable`; seat line errors 400. | `201 {order, tickets}` (`tickets` is `[]` while pending). Order has `items`, `subtotal_cents`, `discount_cents`, `fees_cents`, `tax_cents`, `total_cents`, `status`, `expires_at`. Every listed code is raised, 400s before 409s. Replay returns the stored 201 body. Free orders are `paid` at once. | OK (R9) |
| `POST /api/orders/{orderId}/pay` | `200 {order, tickets}`. Buyer only, member 403, others 404. 400 `invalid_card`. 402 `payment_declined`. 409 `invalid_order_state`, also after `expires_at`. | `200 {order, tickets}`. 404, then 403, then `invalid_card`, then `invalid_order_state`, then 402 last. An overdue order is expired, committed, then 409. | OK (R8) |
| `POST /api/orders/{orderId}/cancel` | `200 {order}`. 409 `invalid_order_state`. Buyer only. | `200 {order}`. Same 404 and 403 as pay. Not pending or overdue is `invalid_order_state`. | OK |
| `GET /api/orders/{orderId}` | `200 {order, tickets}`. Buyer, or owner or staff of the org. B: buyer sees no `code` on tickets someone else holds. | `200 {order, tickets}`. Others 404, uncovered staff 404. For a buyer who is not a covering member, `code` is removed from tickets held by someone else. | OK |
| `GET /api/me/orders` | `200` paginated list of the caller's orders. B: tickets shown, codes hidden as above. | `{items, next_cursor}`. Each item is an order object plus `tickets`. | OK (R5) |
| `GET /api/me/tickets` | `200` paginated tickets whose `holder_email` is the caller's. | `{items, next_cursor}` of ticket objects, matched on the lowercased email, with `code`. | OK |
| `GET /api/orgs/{orgId}/orders` | `200` paginated orders for the org's events. Owner, staff. A: filtered. | `{items, next_cursor}` of order objects, `event_covered` filter. | OK |

### Refunds, ledger and waitlist

| Endpoint | Spec says | Code does | Verdict |
| :---- | :---- | :---- | :---- |
| `POST /api/orgs/{orgId}/orders/{orderId}/refunds` | `201 {refund, order}`. Owner (A: or lead of the event). Ticket of another order 400. 409 `invalid_order_state`, `already_refunded`, `ticket_checked_in`. Idempotent by key. B: amount is price paid plus tax, fees kept. | `201 {refund, order}`, `refund` is `{id, order_id, amount_cents, ticket_ids, created_at}`. Staff 403, lead of the event allowed. 400, then `idempotency_conflict`, then the three 409s. Replay returns the stored 201. `refunded_cents = price + tax`. | OK (R2) |
| `GET /api/orgs/{orgId}/ledger` | `200 {items, next_cursor, summary}`. `summary` is `{gross_cents, refunded_cents, net_cents}` for the whole org; B adds `fees_cents`, `tax_cents`. Owner (A: lead, scoped). | Exactly those three top-level keys and five summary keys. Entries are `{id, order_id, event_id, refund_id, type, amount_cents, created_at}`. Summary ignores the page. Staff with no lead role 403. | OK |
| `POST /api/events/{eventId}/ticket-types/{ttId}/waitlist` | `201 {position}`. Not published 404. Started 409 `sales_closed`. 409 `not_sold_out`, `already_on_waitlist`. | `201 {position}`. All four cases present. | OK |
| `DELETE /api/events/{eventId}/ticket-types/{ttId}/waitlist` | `204`. Not on the list 404. | `204`. 404 when no row was deleted. | OK |
| `GET .../waitlist/me` | `200 {position}`, or 404. | `200 {position}`, 404 when absent. | OK |

### Check-in, attendees, CSV and covers

| Endpoint | Spec says | Code does | Verdict |
| :---- | :---- | :---- | :---- |
| `POST .../events/{eventId}/check-in` | `200 {ticket}` with `checked_in_at`. 409 `already_checked_in`, `ticket_void`. Unknown code or other event 404. B: shows `seat`. | `200 {ticket}`. Ticket has `status`, `checked_in_at`, `seat`. All three errors present, scoped by event. | OK |
| `GET .../events/{eventId}/attendees` | `200` paginated tickets with holder and status. `?q=` on name or email, `%` and `_` literal. | `{items, next_cursor}` of ticket objects. `strpos` on lowercased email and name, so wildcards are literal. | OK |
| `POST .../attendees/import` | `200 {imported, errors}`, errors `[{row, reason}]`, row from 1. 409 `sold_out`. Over 1 MB or 1,000 rows 413 `payload_too_large`. B: seated rows are errors. | `200 {imported, errors}` with `{row, reason}`. `sold_out` rolls everything back. Both 413 cases. Seated rows reported. | OK |
| `GET .../attendees.csv` | `200 text/csv`. Columns `ticket_id, email, name, ticket_type, status, checked_in_at`; B adds `seat` after `ticket_type`. Spreadsheet-safe. | `text/csv`. Header `ticket_id, email, name, ticket_type, seat, status, checked_in_at`. Cells starting with `= + - @`, tab or CR get a leading `'`. No ticket codes. | OK (R4) |
| `PUT .../events/{eventId}/cover` | `200 {cover_url}`. Not PNG or JPEG 400 `unsupported_media_type`. Over 5 MB 413. | `200 {cover_url}`. Type from magic bytes. Size is checked before type. | OK |
| `GET /api/events/{eventId}/cover` | `200` image bytes, correct `Content-Type`, published only. | Bytes with the stored type and `nosniff`. Unpublished or no cover is 404. | OK |

### Webhooks

| Endpoint | Spec says | Code does | Verdict |
| :---- | :---- | :---- | :---- |
| `POST /api/orgs/{orgId}/webhooks` | `201 {webhook, secret}`. Owner (A: lead). Non-http(s) or private target 400. | `201 {webhook, secret}`, `webhook` is `{id, url, events, created_at}`. Staff with no lead role 403. Unknown event type, bad scheme, userinfo or non-global address is 400. | OK |
| `GET /api/orgs/{orgId}/webhooks` | `200` paginated, no secrets. | `{items, next_cursor}` of webhook objects without `secret`. Leads see only their own. | OK |
| `DELETE /api/orgs/{orgId}/webhooks/{webhookId}` | `204` | `204`. Another lead's webhook is 404. | OK |
| `GET .../webhooks/{webhookId}/deliveries` | `200` paginated attempts with `status_code` (null if no response) and `created_at`. | `{items, next_cursor}`, items `{id, status_code, created_at}`. | OK |

### Addendum A: teams

| Endpoint | Spec says | Code does | Verdict |
| :---- | :---- | :---- | :---- |
| `POST /api/orgs/{orgId}/teams` | `201 {team}`. Root: owner only. Child: lead of the parent or an ancestor. 400 `team_too_deep`. Other-org parent 404. | `201 {team}`, `team` is `{id, org_id, name, parent_team_id, created_at}`. Rights re-checked under the org lock. `team_too_deep` past level 5. | OK (R3) |
| `GET /api/orgs/{orgId}/teams` | `200` paginated, each with `id`, `name`, `parent_team_id`. Any member. | `{items, next_cursor}` of team objects. | OK |
| `PATCH /api/orgs/{orgId}/teams/{teamId}` | `200 {team}`. Owner. 400 `team_cycle`, `team_too_deep`. | `200 {team}`. Staff and leads 403. Cycle is checked before depth, depth counts the subtree. | OK |
| `DELETE /api/orgs/{orgId}/teams/{teamId}` | `204`. Owner. 409 `team_not_empty`. | `204`. `team_not_empty` for child teams or events. Memberships cascade. | OK |
| `GET .../teams/{teamId}/members` | `200` paginated `{user, role}`. Any member. | `{items, next_cursor}`, items `{user, role}`. | OK |
| `POST .../teams/{teamId}/members` | `201 {team_id, user, role}`. Not an org member 404. 409 `already_member`. Lead adding a first team 403. | `201 {team_id, user, role}`. All three cases, plus 400 for a role other than `lead` or `member`. | OK (R3) |
| `DELETE .../teams/{teamId}/members/{userId}` | `204`. Not in the team 404. Lead removing a last team 403. | `204`. 404, then 403 for no right or last team. | OK |

### Addendum B: promo codes, seats, tickets

| Endpoint | Spec says | Code does | Verdict |
| :---- | :---- | :---- | :---- |
| `POST .../events/{eventId}/promo-codes` | `201 {promo_code}`. 409 `promo_code_taken`. Field rules 400. Response adds `id`, `redemptions`, `created_at`, code in upper case. | `201 {promo_code}` with `id, event_id, code, discount_type, discount_value, max_redemptions, redemptions, ticket_type_ids, starts_at, ends_at, active, created_at`. Code upper-cased. `promo_code_taken` on conflict. Foreign ticket type 400. | OK |
| `GET .../events/{eventId}/promo-codes` | `200` paginated. | `{items, next_cursor}` of promo code objects. | OK |
| `PATCH .../promo-codes/{promoId}` | `200 {promo_code}`. Only `max_redemptions`, `ends_at`, `active`; other fields 400. 409 `max_redemptions_below_used`. | `200 {promo_code}`. Any other field is 400 (unknown field). `max_redemptions_below_used` under the row lock. | OK |
| `GET /api/events/{eventId}/ticket-types/{ttId}/seats` | No auth, published only. `200` paginated `{label, status}` in creation order; status `available`, `held`, `sold`. | `{items, next_cursor}`, items `{label, status}` ordered by `seq`. Unpublished event, or an unseated type, is 404. | OK |
| `POST /api/tickets/{ticketId}/transfer` | See section 1. | See section 1. | **MISMATCH** |
| `GET /api/tickets/{ticketId}` | `200 {ticket}`. Current holder only, anyone else 404. | `200 {ticket}` with `code`, `seat`, `transfer_count`, `price_paid_cents`, `fee_cents`, `tax_cents`, `refunded_cents`. Non-holders, org members included, get 404. | OK |
