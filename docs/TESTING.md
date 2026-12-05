# Gatehouse testing

Numbers on this page come from `tests/`, the traceability matrix in [`PLAN.md`](PLAN.md) section 8, `scripts/reconcile.sql`, the gate entries in [`../harness/harness-log.md`](../harness/harness-log.md) and the raw [`P5 measurements`](../harness/measurements/).

## Strategy

- **Black-box, written blind.** Tests are HTTP tests with `httpx` against a running container (`BASE_URL`, default `http://localhost:8080`). They were written by the `test-writer` subagent (`.claude/agents/test-writer.md`) from `docs/SPEC.md`, the addenda and the traceability matrix only. That agent may not read `app/` and may not change anything outside `tests/` and `scripts/`. This keeps the tests an independent reading of the spec rather than a mirror of the code. The harness log records a test-writer run for P3 (35 tests); it does not record one for the P4 and PB4 tests, which were committed with the Codex-built code, so those are not blind by construction.
- **Named from the matrix.** Each matrix row (R, A, O, E, D, F, L, W, C, H, N, TA, FT, PC, TR, ST, MB) names the test that must exist and the phase when it must be green.
- **Isolated data.** Every test creates its own users, orgs and events with random suffixes, so tests run in any order.
- **Concurrency tests assert invariants,** not timing: exactly `quantity` tickets sold, one ledger payment row, one 200 on check-in. They use at least 50 parallel requests, and the harness runs `reconcile.sql` after them (below).
- **The app is fixed, not the test.** If a test fails, the builder fixes the app. A test changes only when it contradicts the spec, and the change is logged. Examples in the log: a `Bearer ` (trailing space) case that httpx cannot send was removed (P0); existing exact-shape assertions were extended where Addendum B changed the contract (PB1, PB4, the P4 merge).
- **A phase gate runs against the real container,** not against unit mocks: clean `docker compose down -v && docker compose up -d --build`, the full suite, `scripts/reconcile.sql` returning zero rows, and a log check for errors and secrets.
- **Defense in depth beyond the tests:** the database CHECKs and unique indexes ([`SECURITY.md`](SECURITY.md#database-level-backstops)), and `reconcile.sql` as an independent oracle for the ledger and inventory.

## How to run

```bash
docker compose down -v && docker compose up -d --build        # clean start
curl -s localhost:8080/api/health                             # {"status":"ok"}
BASE_URL=http://localhost:8080 pytest tests -q -x             # the suite (host side)
docker compose exec -T db psql -U gatehouse -d gatehouse < scripts/reconcile.sql   # must print zero rows
docker compose logs app                                       # scan for errors and secrets
```

- `pytest.ini` sets `testpaths = tests` and `pythonpath = tests` (so `conftest` helpers import directly).
- Install the host dependencies with `pip install -r requirements-dev.txt` (Python 3.12). It includes the pinned app dependencies, pytest 8.3.4 and httpx 0.28.1. A few security tests (`tests/security/test_p4_ssrf_dns.py`) import `app.*` modules directly, so run pytest from the repo root.
- Five tests are marked `docker` and skipped unless `GATEHOUSE_DOCKER_TESTS=1` (they restart or recreate containers): `test_restart_persists`, `test_env_override`, `test_env_override_restores_running_config` (`tests/contract/test_runtime.py`), `test_exactly_once_restart` (`tests/contract/test_p4_webhooks.py`) and `test_docs_schema_opt_in_lifecycle` (`tests/contract/test_docs_schema.py`).
- Some tests touch the database through `docker compose exec -T db psql` (helper `psql()` in `tests/conftest.py`), so those need Docker available on the host.
- The webhook receiver tests need the container started with `WEBHOOK_ALLOWED_HOSTS=host.docker.internal`, as the merge gate did. Compose also exposes `ORDER_HOLD_SECONDS`, `WEBHOOK_RETRY_BASE_SECONDS` and `APP_PORT` through `${VAR:-default}`.

## What is in the suite

Counted from the files (`def test_` functions) after the contract audit fixes:

| Folder | Files | Test functions | Content |
|---|---|---|---|
| `tests/contract/` | 21 | 191 | Spec rules by area: auth, orgs, events, orders, refunds, ledger, waitlist, check-in, teams, fees and tax, promo codes, transfers, seats, P4 webhooks, attendees and covers, pagination, runtime, opt-in OpenAPI |
| `tests/security/` | 14 | 59 | Tenancy and priority matrices, team visibility, SSRF, log privacy, P0 review regressions, token handling, authenticated malformed input, PAN persistence and real-secret checks, Fable review regressions (webhook URL parsing, DNS deadline, unresolvable hosts, transfer privacy, order limits), contract audit regressions (transfer response without code, login limit after exactly 10 failures, refunds of refunded tickets, plain CSV header) |
| `tests/concurrency/` | 9 | 17 | Races on orders, refunds, waitlist, teams, promo codes, transfers, seats, imports, locked checkout-limit regression, webhook delivery isolation |
| **Total** | **44** | **267** | |

The collection contains **352 cases** (303 at P5), more than the function count because several tests are parametrized (pagination variants, release modes, seat price modes, URL lists). The two direct docs checks select enabled/disabled mode with `GATEHOUSE_DOCS_ENABLED=1/0`; the Docker lifecycle case verifies both modes.

### Last recorded gates

| Gate | Result | Source |
|---|---|---|
| Contract audit fixes (18:10 to 18:16 EST) | Clean `down -v` rebuild; **351 passed, 1 docs-enabled-only skip, 397.68 s**, all 5 Docker lifecycle checks enabled; `reconcile.sql` **zero rows**; app logs **14 lines, no errors, 0 known-secret matches** | harness log, contract audit entry |
| Fable review fixes (17:31 to 17:38 EST) | Clean `down -v` rebuild; **347 passed, 1 docs-enabled-only skip, 392.28 s**, all 5 Docker lifecycle checks enabled; `reconcile.sql` **zero rows**; app logs **14 lines, no errors, 0 known-secret matches** | harness log, Fable review entry |
| P5 final measurements | **302 passed, 1 docs-mode-only skip, 366.81 s**, all 5 Docker lifecycle checks enabled; complementary disabled-docs check **1 passed in 0.07 s**; both DBs reconcile **zero rows**; gate logs **14 lines, no errors or known secrets** | `harness/measurements/suite-final.txt`, final P5 harness entry |
| Merge of P4 and Addendum B (`ef79ba6`, 15:52) | **285 passed, 3 Docker-only skipped, 225.80 s**; `reconcile.sql` zero rows; app logs 25 lines, no errors, 500s or secrets | harness log, merge gate |
| PB4 (`7a14e40`, 15:40) | 223 passed, 2 skipped, 130.27 s | harness log |
| P4 branch integration (`c083df4`, 14:38) | 206 passed, 3 skipped, 277.27 s; the 3 Docker tests passed separately in 50.42 s (209 total) | harness log |

Two final review rounds are fully fixed: **11 findings from Astra** (6 medium, 5 low) and **6 from Fable** (1 medium, 5 low), each with a regression test. Historically, the Astra review of `e0409bf` recorded **287 passed, 1 failed in 272.99 s** with Docker enabled (the env-override test left an empty webhook allowlist, breaking a later receiver test). The final review-fix gate resolved that configuration isolation; P5 ran all five current Docker cases successfully. The P5 suite's only skip is the direct disabled-mode check on a docs-enabled target, covered by the separate run above and by the lifecycle test. Per-phase counts are in [`../HARNESS.md`](../HARNESS.md#gate-table).

## Concurrency tests and what each proves

Numbers are the load the harness log records for each test.

| Test | File | What it proves |
|---|---|---|
| `test_no_oversell_200_clients` | `tests/concurrency/test_orders_concurrency.py` | 200 buyers on quantity 50 sell exactly 50 (150 get `sold_out`); then 50 concurrent pays give 50 tickets and 50 ledger rows |
| `test_idem_race` | same | 50 same-key creates give one order |
| `test_double_pay_race` | same | 50 concurrent pays of one order give one 200 and one ledger row |
| `test_concurrent_buy_pay_cancel_mix` | same | A mixed multi-line buy, pay and cancel run keeps counters and ledger consistent |
| `test_ledger_invariant_load` | `tests/concurrency/test_p3_concurrency.py` | 4 bursts of 51 to 70 mixed buy, pay, refund, cancel and event-cancel requests over 3 events keep the ledger invariant |
| `test_refund_overlap_race` | same | Overlapping refund races end with `reconcile.sql` at zero rows (the harness log records no failure) |
| `test_waitlist_release_race` | same | 30 joins then 3 waves of 50 releases promote exactly one person per released unit, nobody twice |
| `test_refund_idem_race` | `tests/contract/test_refunds.py` | A 50-way same-key refund race gives one refund and one ledger entry |
| `test_checkin_race` | `tests/contract/test_cancel_checkin.py` | 50 same-code check-ins give exactly one 200 |
| `test_last_owner_race`, `_mass_self_demotion`, `_mutual_delete` | `tests/contract/test_orgs.py` | Mutual demotion (10 rounds) and 50 owners demoting themselves never leave an org without an owner |
| `test_team_tree_race`, `_depth`, `_storm` | `tests/concurrency/test_teams_concurrency.py` | 4 rounds of 25 A-under-B and B-under-A pairs give one winner and one `team_cycle` each; 25 depth races give exactly one winner; a 50-move random storm leaves the tree acyclic and at most 5 deep |
| `test_promo_redemption_race` | `tests/concurrency/test_promo_concurrency.py` | 55 users on a max-5 code give exactly 5 orders; 3 users with 20 keys each get one order each; 10 copies of one key replay one 201; cancels and expiries never push redemptions above the max |
| `test_transfer_races` | `tests/concurrency/test_transfer_concurrency.py` | 50 rounds each of transfer vs check-in, vs refund and vs transfer have exactly one winner; 50 parallel transfers of one ticket give one 200 |
| `test_seat_overlap_race` | `tests/concurrency/test_seats_concurrency.py` | 25 overlapping pairs each for paid and free types, in opposite seat order: one winner per pair, no duplicate seat, no 500, no timeout |
| `test_seat_same_claim_many_callers` | same | 50 callers claiming one seat: one winner |
| `test_import_capacity_race` | `tests/concurrency/test_p4_import.py` | Two imports competing for the last unit never create partial tickets |
| `test_login_rate_limit_concurrent` | `tests/security/test_review_p0.py` | Concurrent wrong guesses cannot exceed the login threshold |
| `test_hanging_endpoint_does_not_block_other_work` | `tests/concurrency/test_webhook_delivery_isolation.py` | With 8 deliveries queued for an endpoint that never answers, another org's delivery arrives in under 3 s, a backdated order expires in under 3 s, and the hanging webhook never has two requests in flight |
| `test_exactly_once_logical_concurrent_action` and `test_exactly_once_restart` | `tests/contract/test_p4_webhooks.py` | One logical delivery per subscribed webhook under concurrency and across a restart (the restart test needs `GATEHOUSE_DOCKER_TESTS=1`) |

## `reconcile.sql` invariants in plain words

`scripts/reconcile.sql` returns one row per violated invariant and nothing when the database is healthy. It was written by the builder, not the test-writer, because it needs the schema (decision 50). It has **30 checks**:

**Inventory and waitlist**

1. `sold_count` equals the number of non-void tickets of the ticket type.
2. `held_count` equals the quantity in pending orders for the ticket type.
3. A waitlist is never non-empty while units remain, for published events that have not started (DECISIONS P-8).
4. A cancelled event has zero counters, no waitlist and no live tickets.

**Ledger and money**

5. Ledger `payment` total equals the `total_cents` of every order that was ever paid.
6. Ledger `refund` total equals the sum of `refunded_cents` over void tickets.
7. Every paid order with a total above 0 has exactly one payment entry.
8. No payment entry exists for an unpaid or free order, and each payment equals its order's total.
9. For every paid order and ticket type, the ticket count equals the item quantity.
10. An order that was never paid has no tickets.

**Teams**

11. A team's depth is its parent's depth plus 1.
12. No team is deeper than 5.

**Refunds**

13. A ticket is `void` if and only if it has `refunded_cents`.
14. A refund's amount equals the sum of its tickets' `refunded_cents`.
15. Every refund has exactly one matching ledger entry (same order, amount and refund id).
16. Order status matches its tickets: `paid` has no void ticket, `refunded` has no live ticket, `partially_refunded` has both, and `pending`, `cancelled` and `expired` have none.
17. No pending order exists on a cancelled event.

**Pricing (Addendum B, fees and tax)**

18. Order totals equal the sum of their items (subtotal, discount, fees, tax, total).
19. Each ticket's price, fee and tax equal its order item's per-unit values (price minus discount).
20. A complimentary ticket costs nothing (price, fee and tax are all 0).
21. A refund's fee and tax parts equal the sum over its tickets (fees only for event cancellations).

**Promo codes**

22. A promo code's `redemptions` equals its active redemption rows.
23. No active redemption sits on an expired or cancelled order.
24. No released redemption sits on a pending or paid order.
25. Every order with a promo code has a redemption row.

**Seats**

26. For a seated ticket type, the seat rows match the counters: total seats equal `quantity`, and held, sold and available seats equal `held_count`, `sold_count` and the rest.
27. Every live seated ticket points to a sold seat of the same order, type and label.
28. A seat that is not available has an order allocation, held seats belong to pending orders, and sold seats have a live ticket.
29. A seated order item's quantity equals its allocated seats.
30. A ticket has a seat if and only if its type is seated, and the seat matches the ticket's type and label.

## Traceability summary

The matrix in `docs/PLAN.md` section 8 (plus the P4 + B integration table) has **176 rows**. Counted by the phase column:

| Phase | Rows | First to last | Notes |
|---|---|---|---|
| P0 Foundation | 13 | R1 to A8 | runtime contract, auth |
| P1 Tenancy and catalogue | 21 | R7 to E13 | orgs, events, ticket types, public catalogue |
| P2 Orders core | 27 | E14 to D25 | orders, idempotency, pay, expiry |
| PA Teams (Addendum A) | 18 | TA1 to TA18 | includes TA12 and TA13 (extended at P3 and P4) |
| P3 Money and queue | 27 | E9 to TA25 | refunds, ledger, waitlist, cancel, check-in, three team rows |
| P4 Edge | 23 | F7 to TA22 | webhooks, attendees, CSV, covers, lead webhooks |
| PB1 Fees and tax | 9 | FT1 to FT9 | |
| PB2 Promo codes | 9 | PC1 to PC9 | |
| PB3 Transfers | 8 | TR1 to TR8 | |
| PB4 Reserved seats | 9 | ST1 to ST9 | |
| P4 + B integration | 4 | MB1 to MB4 | transfer webhooks, seated CSV, attendees, export |
| Cross-phase | 3 | R5, R6, R9 | priority, cross-tenant, pagination, applied to every route group added |
| P5 Hardening | 5 | R10, D18, N1, N2, N3 | 3 named regressions plus real load/fuzz/scanner evidence |
| **Total** | **176** | | |

Row-to-test linkage, checked by matching the matrix's test names against the `def test_` names in `tests/`:

- **159 of 176** rows name tests that exist with exactly the planned function names.
- **15 P4 rows** are covered by differently named tests written on the P4 branch: C4 and C5 (`test_import_valid_and_attendee_search`), C10 and C12 (`test_cover_sniff_serve_replace`), C11 (`test_cover_limit_and_draft_private`), H2 to H4 (`test_payload_signature_and_deliveries_list`), H5 (`test_async_delivery_timeout`), H6 (`test_retry_schedule_no_redirects`), H8 and H9 (`test_url_scheme_ssrf_matrix`, plus the `test_ssrf_*` security tests), H10 (`test_allowed_hosts_exact_case_insensitive`), TA21 and TA22 (`test_lead_webhooks_crud_and_filtering`).
- **All 5 P5 rows now have evidence:** R10 (`test_fuzz_no_500`, plus Schemathesis), D18 (`test_card_not_persisted`) and N2 (`test_no_secrets_in_logs`) are in `tests/security/test_p5_hardening.py`; N1 is `scripts/load.py` with recorded samples and N3 is the real gitleaks scan. Thus **174 rows map to tests (159 exact + 15 aliases), 2 to tools, 0 uncovered rows**. This is traceability, not exhaustive path/branch coverage.
- R5, R6 and R9 are applied as matrices over each route group: teams (7 routes), P3 (6 routes), promo (3), transfers (2), seat map (1), through `test_error_priority_matrix*`, `test_cross_tenant_404_matrix*` and the `test_pagination_*` family.

Matrix rows are "rules covered", not "assertions": a row can be covered by one test with many assertions.

## P5 load measurement

The API-seeded org has exactly **100 events, 10,000 tickets and 5,000 payment
ledger entries** (5,000 paid two-ticket orders). API page walks and independent
database counts verified those counts. The 50-client, 60-second mixed run
completed **25,240 requests at 420.67 requests/s, with zero errors**. Each client
has one in-flight request, all seven routes receive equal admissions, lists use
the default limit 50 and follow cursors, and order writes use new idempotency
keys. A five-second warmup is excluded; percentiles include response parsing.

Per-route p95 (milliseconds):
- Public event list: **161.07** (3,606 requests).
- Public event detail: **171.60** (3,606).
- Order detail: **218.69** (3,606).
- Org order list: **208.55** (3,606).
- Attendee list: **199.24** (3,606).
- Ledger: **220.10** (3,605).
- Order creation: **327.86** (3,605).

All seven pass the 500 ms p95 target. The aggregate p95 is **232.80 ms**; the
maximum individual request was 633.40 ms, which is not the p95 criterion.
No index or query changes were made. See [`load.json`](../harness/measurements/load.json)
for p50/p95/p99/max, status and cursor counts, and
[`measurement instructions`](../harness/measurements/README.md) for reproduction
and machine resources.

## P5 fuzz and scans

With `ENABLE_DOCS=1`, Schemathesis 4.35.0 tested all **57 operations**:
**3,570 generated cases passed in 23.40 s; zero server errors**. An additional
run using a fresh owner, live parent-scoped IDs and bearer auth passed
**3,386 cases across 46 operations in 27.73 s**, again with **zero server errors**.
The first run's auth/missing-data warnings and the second run's 11 exclusions
and remaining validation/missing-data warnings are preserved in
[`fuzz-final.txt`](../harness/measurements/fuzz-final.txt) and
[`fuzz-authenticated-final.txt`](../harness/measurements/fuzz-authenticated-final.txt).
This is **6,956 generated cases**, not exhaustive stateful coverage. Earlier
successful runs are retained separately; the final reruns followed a docs
regression fix marking the required Idempotency-Key header correctly.

The initial root schema URL returned 404 and the API-prefixed schema contained
zero operations. The repair exposes `/openapi.json` and `/api/openapi.json`
only with `ENABLE_DOCS=1`, describing the existing input models without adding
FastAPI body/path validation or changing handler behavior. Both schema routes
remain disabled by default.

Semgrep **1.188.0** ran **290 applicable rules on 73 app files**: **0 findings,
0 errors**. Gitleaks **8.30.1** scanned **18 non-merge commits across all
available refs**: **0 findings**. Both exited 0; raw reports and scanner limits
are in [`harness/measurements/`](../harness/measurements/).
