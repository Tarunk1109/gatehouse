# Phase PB: Addendum B (fees and tax, promo codes, transfers, reserved seats)

**Status (15:40):** PB1–PB4 are built and green on `master` (PB1–PB3 Claude, PB4 Codex). PB4 clean rebuild gate: 223 passed, 2 Docker-only tests skipped; `reconcile.sql` returned zero rows; app logs had no secrets or 500s. Migration 007 implements seats; decisions 115–124 record PB4. The P4 merge items below remain applicable.

Approved 2026-12-05 with two changes: `GET /api/me/orders` omits codes like `GET /orders/{id}` (TR6), and no security-reviewer pass after PB4 (Codex reviews).

## Context
Addendum B (`docs/addenda/B.md`) is scored spec. It changes order pricing, adds promo codes,
ticket transfers and reserved seats. P0–P3 and PA are green on `master`. Codex is building P4
(webhooks delivery, attendees, CSV, covers) on `p4-edge` (no commits yet). PB ships in 4 slices.
Each slice gets its own migration, tests, gate and commit, so a finished slice is safe if time
runs out. On approval this plan is saved as `docs/plans/PB.md`, PLAN.md gets a §12 (B contract)
and the traceability rows below, and the phase-order conflict goes in DECISIONS as P-9.

**Key facts from the code that shape the design**
- Pending orders have **no tickets**. Tickets are issued at pay (`orders/service.py:issue_tickets`).
  So the prices fixed at order creation go on `order_items` (per unit) and are copied onto tickets at issue.
- Ticket type rows, locked in id order, are the inventory mutex (`inventory/service.py:lock_ticket_types`).
  Seats live under that same lock, so seat contention needs no new lock class and can't time out.
- `tickets.refunded_cents` already exists (migration 003), and reconcile already uses it.
- The idempotency fingerprint is `order|event|tt:qty,...` (`orders/service.py:_fingerprint`).
- `emit()` refuses unknown types (`webhooks/outbox.py:EVENT_TYPES`). **Decided:** add
  `"ticket.transferred"` there. It's the one line PB changes under `app/webhooks`, and it's a merge item.

## Lock order (extends CLAUDE.md rule 5; written to PLAN §12 and DECISIONS P-10)
idempotency key > org > event > orders (id asc) > tickets (id asc) > ticket types (id asc)
> **seats** (only while holding their ticket type lock) > **promo codes** (id asc) > waitlist > inserts.
- Promo rows come after ticket types because order release (cancel, expiry) already holds ticket type
  locks when it gives back a redemption. Create takes ticket types first, then the promo row, so the two can't deadlock.
- Transfer: event `FOR SHARE` > that ticket `FOR NO KEY UPDATE`. This matches refund (event > order > tickets)
  and check-in (event > conditional UPDATE on the ticket).
- Promo PATCH: event `FOR SHARE` > promo row.

## Single writers (add to CLAUDE.md "Non-negotiables" rule 4 wording in PLAN §12)
- Seat state changes and counter changes stay in `app/inventory/service.py`.
- Promo `redemptions` and `promo_redemptions` rows are written only in `app/promos/service.py`.
- New response shapes go only in `app/serializers.py`. They're append-only, and existing keys never change.

---

## Slice 1: Fees and tax (`PB1: fees and tax, gate green`)
**Migration `004_fees_tax.sql`**
- `ticket_types.fee_cents int NOT NULL DEFAULT 0 CHECK 0..100000000`
- `events.tax_rate_bps int NOT NULL DEFAULT 0 CHECK 0..2500`
- `order_items`: `unit_discount_cents`, `unit_fee_cents`, `unit_tax_cents` int NOT NULL DEFAULT 0, plus `CHECK unit_discount_cents <= unit_price_cents`.
- `orders`: `subtotal_cents`, `discount_cents`, `fees_cents`, `tax_cents` bigint NOT NULL DEFAULT 0. Existing rows get `subtotal_cents = total_cents`, then add `CHECK total_cents = subtotal_cents - discount_cents + fees_cents + tax_cents`.
- `tickets`: `fee_cents`, `tax_cents` int NOT NULL DEFAULT 0 (the defaults make CSV comps cost 0 automatically), plus `CHECK refunded_cents <= price_cents + fee_cents + tax_cents`.
- `refunds`: `fee_cents`, `tax_cents` bigint NOT NULL DEFAULT 0 (the fee and tax parts that were paid back).

**Code**
- `events/schemas.py`: add `tax_rate_bps` to event create and PATCH, and `fee_cents` to ticket type create and PATCH. `events/service.py` writes and reads them. The `events.*` and `ticket_types.*` SELECT lists, plus `visibility.load_event`, gain the columns. The serializers `event` (adds `tax_rate_bps`) and `ticket_type` (adds `fee_cents`) show them on public and org routes.
- New `app/orders/pricing.py` (pure functions, no DB): `discount(price, promo)`, `tax(base, bps) = (base*bps + 5000) // 10000` (halves round up), and `price_line(tt, bps, promo) -> unit values`.
- `orders/service.create_order`: reads `tax_rate_bps` in the event `FOR SHARE` query, prices each line from the **locked** ticket type rows, and inserts the order totals and item unit values. Total = Σ qty×(price − discount + fee + tax). The order is free only when total is 0 (a ticket with price 0 and a fee is pending).
- `issue_tickets`: copies `price_cents = unit_price − unit_discount` (meaning price_paid), `fee_cents` and `tax_cents` from the item.
- `inventory.promote` / `waitlist.create_promoted_order`: a promoted order is priced at the current price + fee + tax, with no promo. It's free only when that total is 0. That replaces the `price_cents == 0` test in `inventory.py:91`. `lock_ticket_types` selects `fee_cents`, and promote reads the event's `tax_rate_bps`.
- `refunds/service.refund`: `refunded_cents = price_cents + tax_cents`. `events/service.cancel_event`: `refunded_cents = price_cents + fee_cents + tax_cents`. `refunds.record_refund` also fills `refunds.fee_cents` (only when the reason is `event_cancelled`) and `tax_cents`.
- `ledger/routes.py` summary: `fees_cents = Σ o.fees_cents (paid orders) − Σ r.fee_cents`, and `tax_cents` the same way. Both use the same `event_led` filter as the page, so a lead's summary stays scoped.
- Serializers (append-only):
  - `order`: + `subtotal_cents, discount_cents, fees_cents, tax_cents`
  - `order_item`: + `unit_discount_cents, unit_fee_cents, unit_tax_cents`
  - `ticket`: + `price_paid_cents, fee_cents, tax_cents, refunded_cents`
  - `ledger_summary`: + `fees_cents, tax_cents`
- One shared `TICKET_COLUMNS` constant in `orders/service.py`, used by every ticket SELECT (`load_tickets`, `/me/tickets`, check-in RETURNING). Codex reuses it in P4.
- `scripts/reconcile.sql`: + order totals equal the sum of items; Σ refunds.amount equals Σ refunded_cents per refund; ticket price values equal their item's unit values.

**Gate tests (test-writer, from spec):** FT1–FT9 below, plus the R5/R6/R9 regressions. Full suite and reconcile both green.

## Slice 2: Promo codes (`PB2: promo codes, gate green`)
**Migration `005_promo_codes.sql`**
- `promo_codes(id, seq, org_id, event_id, code text /*upper*/, discount_type CHECK IN (percent, amount), discount_value int CHECK >= 1, CHECK percent ≤ 100, max_redemptions int NULL CHECK >= 1, redemptions int NOT NULL DEFAULT 0 CHECK >= 0, CHECK (max_redemptions IS NULL OR redemptions <= max_redemptions), ticket_type_ids uuid[] NOT NULL DEFAULT '{}', starts_at, ends_at, CHECK ends_at > starts_at, active bool DEFAULT true, created_at, UNIQUE(event_id, code))`, with an index on `(event_id, seq)`.
- `promo_redemptions(id, promo_code_id, user_id, order_id UNIQUE, active bool)`, plus a **partial unique index `(promo_code_id, user_id) WHERE active`**. Together with the CHECK above, this means the database itself can never record over-redemption or a double redemption.
- `orders.promo_code_id uuid NULL REFERENCES promo_codes`.

**New module `app/promos/`** (routes, schemas, service), wired into `main.py`'s router list.
- Routes: POST, GET (paginated on seq), PATCH. Pipeline: `visibility.load_access` > `load_event` > promo lookup `WHERE id AND event_id` (404) > `access.require("events.write")` (list uses `events.view`) > body (400) > service (409).
- Create: code `^[A-Za-z0-9-]{4,32}$`, stored upper-case. `ticket_type_ids` must be types of this event (unknown, malformed or another event's id is 400, duplicates are collapsed). Window bounds are parsed like sales windows. `INSERT ... ON CONFLICT DO NOTHING` gives 409 `promo_code_taken`. A cancelled event gives 409 `event_cancelled`.
- PATCH: only `max_redemptions` (null means unlimited), `ends_at` (null clears it) and `active`. Any other field is 400. Under the promo row lock, a new max below `redemptions` is 409 `max_redemptions_below_used`.
- Order time (`orders/schemas.py` gains `promo_code: str | None`):
  - The 400 phase runs unlocked: unknown, inactive, outside its window (DB `now()`), or not eligible for any line all give 400 `invalid_promo_code` with one message. A malformed string gets the same answer. It runs after the other body 400s and before `idempotency_conflict`.
  - The fingerprint gains `|promo:CODE` when a code is sent, so a different code, or a code where there was none, conflicts. Replays return before any check, so a replay is never counted.
  - Under the lock (after ticket types): `promos.redeem()` locks the promo row and re-checks validity (400). Then 409 `promo_code_already_used` (an active redemption for this user), then 409 `promo_code_exhausted`. Otherwise it inserts the redemption and adds 1 to `redemptions`.
  - Discounts apply only to eligible lines and never to fees.
- Release: `_end_pending` (cancel, expiry, sweeper) and event cancel (its pending orders) call `promos.release(order)`, which deactivates the redemption and subtracts 1. Refunds never call it. Waitlist orders never carry a code.
- Serializers: `promo_code` gives `{id, event_id, code, discount_type, discount_value, max_redemptions, redemptions, ticket_type_ids, starts_at, ends_at, active, created_at}`. `order` gains `promo_code` (string or null).
- `errors.py`: add `invalid_promo_code` (400), and `promo_code_taken`, `promo_code_exhausted`, `promo_code_already_used`, `max_redemptions_below_used` (409).
- reconcile: `redemptions` equals the count of active redemptions; every active redemption's order is pending or was paid.

## Slice 3: Transfers (`PB3: transfers, gate green`)
**Migration `006_transfers.sql`**: `tickets.transfer_count int NOT NULL DEFAULT 0 CHECK 0..3`, and a functional index on `lower(holder_email)` if the existing holder index doesn't cover it. Emails are already stored lowercased, so the existing index probably works. I'll check.

**New module `app/transfers/`**
- `GET /api/tickets/{ticketId}`: 401, then `WHERE id = :id AND holder_email = :caller_email`. Anyone else gets 404. Returns `200 {ticket}` with its code.
- `POST /api/tickets/{ticketId}/transfer`:
  1. 401, then the holder lookup (404).
  2. Body `{to_email}`: a valid email, normalized, and different from the holder's email, else 400.
  3. Lock event `FOR SHARE`, then the ticket `FOR NO KEY UPDATE`. Re-check the holder; if it changed, 404 (this decides the transfer-vs-transfer race).
  4. Then 409s in this order: `ticket_void`, `ticket_checked_in`, `transfer_closed` (event not published, or `starts_at <= now()`), `transfer_limit_reached` (count is 3).
  5. UPDATE `holder_email`, `holder_name` (the recipient's account name if one exists, else null), a new `code` from `new_ticket_code()`, and `transfer_count + 1`.
  6. `emit(org, "ticket.transferred", {ticket: ticket_webhook(row), from_email, to_email}, event_id=...)`.
- The races, under READ COMMITTED:
  - Check-in's `UPDATE ... WHERE code = :old AND status = 'valid'` re-evaluates after the transfer commits, matches nothing, and the classify SELECT finds no row, so 404. If check-in wins, the transfer sees `checked_in` and gets 409.
  - If refund wins, the transfer sees `void` and gets 409 `ticket_void`. If the transfer wins, the refund still voids the ticket.
- Code visibility: `orders/routes.get_order`. If the caller views as the buyer and isn't an org member covering the event, `code` is **omitted** on tickets whose `holder_email` isn't the caller's email (new `serializers.ticket_for_buyer`). Org members see every code. **`GET /api/me/orders` does the same (approved change 1):** each list item gains a `tickets` array (loaded for the whole page with `= ANY(:ids)`, no N+1) and omits `code` on tickets whose `holder_email` is not the caller's. `/me/tickets` is already holder-scoped.
- `outbox.EVENT_TYPES` += `ticket.transferred` (the one-line `app/webhooks` change).
- reconcile: `transfer_count` is between 0 and 3, and codes are unique (the constraint already exists).

## Slice 4: Reserved seats (`PB4: reserved seats, gate green`)
**Migration `007_seats.sql`**
- `ticket_types.seated bool NOT NULL DEFAULT false`
- `seats(id, seq, ticket_type_id, label, label_key /*upper*/, state CHECK IN (available, held, sold), order_id NULL, UNIQUE(ticket_type_id, label_key), CHECK ((state = 'available') = (order_id IS NULL)))`, with an index on `(ticket_type_id, seq)`
- `order_seats(order_id, seat_id, ticket_type_id, PK(order_id, seat_id))`: the seats an order bought. It never changes, and it feeds `items[].seats` and ticket issue.
- `tickets.seat_id uuid NULL REFERENCES seats`, `tickets.seat_label text NULL`
- Backstop: **partial unique `tickets(seat_id) WHERE seat_id IS NOT NULL AND status <> 'void'`**, so a seat can never be sold twice

**Code**
- Ticket type create takes exactly one of `seats` (1–5,000 labels matching `^[A-Za-z0-9-]{1,10}$`, unique ignoring case, else 400) or `quantity`. Seats are inserted with one `unnest` statement, and `quantity = len(seats)`. PATCH with `quantity` or `seats` on a seated type is 400. The serializer adds `seated`.
- Public `GET /api/events/{eventId}/ticket-types/{ttId}/seats`: published event, and a ticket type in that event (404). An unseated type is 404. Returns a list of `{label, status}` paginated on seq.
- Order lines: `{ticket_type_id, quantity}` or `{ticket_type_id, seats}`. Each of these is 400 `validation_error`, checked unlocked (labels never change): both or neither, quantity on a seated type, seats on an unseated type, an unknown label, or the same seat twice (also across merged lines). `max_per_order` counts seats. The fingerprint is `tt:S:<sorted upper labels>`.
- Under the ticket type lock, `inventory.hold_seats(tt, keys, order_id, sold)` runs a conditional `UPDATE seats ... WHERE label_key = ANY(:k) AND state = 'available'`. Fewer rows than asked raises 409 `seat_unavailable`, and everything rolls back, the idempotency key included. Unseated `sold_out` lines are checked first. Counters move as they do today.
- Every seat transition lives in `inventory`:
  - Pay: held to sold.
  - Expiry and cancel: held to available, through `seats.order_id`.
  - Refund: the ticket's seat goes to available.
  - Event cancel: every seat goes to available.
  - After each release, `promote` gives the **lowest-seq available seat** (the freed one) to the first person in line, as a pending order for that seat (or paid if its total is 0), with `order_seats` filled.
- `issue_tickets` creates one ticket per seat from `order_seats`, with `seat_id` and `seat_label`. Serializers: `ticket` + `seat`, and `order_item` + `seats` (labels, or null for unseated). Transfers keep the seat with no extra work.
- reconcile, for seated types: held seats equal `held_count`, sold seats equal `sold_count`, available seats equal remaining, and every live seated ticket points at a `sold` seat.

---

## Traceability rows to add to PLAN §8 (test names for test-writer)
| # | Rule | Test | Phase |
|---|---|---|---|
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
R5/R6/R9 extend to the 3 promo routes, the 2 ticket routes and the seat map.

## Spec gaps for DECISIONS.md (89+), logged in the slice that decides them
1. Ticket `price_cents` stays and equals `price_paid_cents`.
2. The order and item shape additions listed above. Items gain `seats` (null when unseated).
3. Promoted orders are priced at the current price, fee and tax, with no promo.
4. Ledger `fees_cents`/`tax_cents` come from order and refund rows, with the same lead scope as `summary`.
5. Promo create/PATCH on a cancelled event is 409 `event_cancelled`. Listing still works.
6. 409 order on order create: `idempotency_conflict` > `sales_closed` > `sold_out` > `seat_unavailable` > `promo_code_already_used` > `promo_code_exhausted`. `invalid_promo_code` is the last 400.
7. `promo_code: null` means no code. A non-string is `validation_error`. A malformed string is `invalid_promo_code`.
8. The promo window is `[starts_at, ends_at)`. PATCH `ends_at` must stay after `starts_at`, and null clears it.
9. A code counts as applying when the order has an eligible ticket type, even if the discount works out to 0.
10. Event cancellation releases the redemptions of its pending orders.
11. Transfer: `holder_name` becomes the recipient's account name, or null. `to_email` is normalized.
12. Transfer 409 order: `ticket_void` > `ticket_checked_in` > `transfer_closed` > `transfer_limit_reached`.
13. Complimentary tickets can be transferred.
14. `GET /tickets/{id}` is holder-only, org members included (they use the attendee routes).
15. A buyer whose ticket was passed on gets the ticket with the `code` key left out, on `GET /orders/{id}` and on `GET /me/orders` (whose items gain a `tickets` array). Org members who cover the event see every code.
16. Idempotency replays return the stored snapshot, which may hold a code that no longer works.
17. Seat labels are unique ignoring case, and a duplicate is 400.
18. The seat map of an unseated type is 404.
19. Waitlist promotion gives the freed seat (the lowest-seq available one).
20. PATCH with `quantity` on a seated type is 400, even when the value is unchanged.

## Merge items for Codex's P4 (also appended to `docs/plans/PB.md`)
1. `outbox.EVENT_TYPES` gains `ticket.transferred` on master (keep it when merging). Webhook create must accept it as a subscribable type. Its payload is `{ticket (no code), from_email, to_email}`, and it follows lead filtering through `event_id`.
2. CSV import: a row for a seated ticket type goes in `errors` (for example "ticket type is seated"). Comp tickets insert `price_cents = 0` and leave `fee_cents`/`tax_cents` at their DB default of 0, with `seat_id` null. Capacity goes through `inventory`.
3. The attendee list returns `serializers.ticket` rows, which now include `seat`. Select with `orders.service.TICKET_COLUMNS`. Search and display use the current holder.
4. The CSV export columns become `ticket_id,email,name,ticket_type,seat,status,checked_in_at`.
5. Migrations: PB uses 004–007. P4 keeps 010, and 008–009 stay free.
6. Covers: nothing.

## Per-slice workflow
1. Write the migration, code, serializers and errors, plus the DECISIONS rows.
2. The `test-writer` subagent writes that slice's tests from B.md and the traceability rows only (contract, concurrency, security/visibility).
3. Gate: `docker compose down -v && docker compose up -d --build`, health check, then `BASE_URL=http://localhost:8080 pytest tests -q -x` (full suite), `reconcile.sql` returning zero rows, and `docker compose logs app` with no secrets.
4. Commit `PBn: <slice>, gate green` and push. Then one `harness/harness-log.md` entry (gate time, bugs caught, test count). On the last slice, update the Addendum B row.
5. No security-reviewer pass after PB4 (approved change 2): Codex does the security review.

## Critical files
`migrations/004–007_*.sql`, `app/orders/{service,routes,schemas,pricing}.py`, `app/inventory/service.py`,
`app/waitlist/service.py`, `app/refunds/service.py`, `app/events/{service,routes,schemas}.py`,
`app/ledger/routes.py`, `app/checkin/service.py`, `app/serializers.py`, `app/core/errors.py`,
`app/main.py`, new `app/promos/`, `app/transfers/`, `app/webhooks/outbox.py` (one line),
`scripts/reconcile.sql`, `docs/PLAN.md`, `docs/plans/PB.md`, `DECISIONS.md`, `harness/harness-log.md`.

## P4 merge integration completed

The four merge items are implemented on the merged branch: all six webhook types can be subscribed together; transfer payloads retain the seat, omit the code and use existing lead filtering; seated CSV rows are errors while unseated comps cost zero through inventory; attendees use the shared ticket columns and current holder; exports add `seat` after `ticket_type`. Master retains its order, refund, waitlist, inventory, check-in, promo, transfer and seat implementation. Compose keeps `${APP_PORT:-8080}:8080`.

Regression coverage is in `tests/contract/test_p4_addendum_b_merge.py` and `tests/security/test_p4_webhook_log_privacy.py`. HTTPX informational request logs are suppressed to prevent callback query credentials reaching app logs. The final gate result and pushed merge commit are recorded in `harness/harness-log.md`.
