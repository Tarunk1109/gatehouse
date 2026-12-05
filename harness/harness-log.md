# Harness log

Append one line per event as it happens. This feeds the Harness Engineering Report in HARNESS.md.

## Gates
| Phase | Gate passed at | Notes |
|---|---|---|
| P0 Foundation | 12:12 | Clean `down -v && up` healthy in 7 s. 24/24 tests green (22 contract/security + R2 restart, R3 env override). Malformed JSON, unknown route, wrong method, NUL byte, lone surrogate, 2 MB body all give enveloped 4xx. `ORDER_HOLD_SECONDS=2` confirmed in app settings. No secrets in logs. |
| P1 Tenancy + catalogue | 12:31 | Clean `down -v && up` healthy in 2 s. 53 passed, 2 skipped (docker-only). New: O1-O8, E1-E8, E10-E13, E15 (no-orders part), R5 priority matrix and R6 cross-tenant matrix over all 14 P1 org routes plus public, R7, R9 on 4 lists at 101 items. Mutual-demotion race: 10 rounds per run plus 50-owner mass self-demotion, all green. E14/E16 moved to P2 (DECISIONS P-3). Tests passed on first run, so the suite caught no app bugs this phase. No errors or secrets in logs. |
| P2 Orders core | 12:59 | Clean `down -v && up` healthy in 6 s. 93 passed, 2 skipped; docker tests (R2 restart, R3 env) 2 passed. New: D1-D17, D19-D25, E14-E16 (moved from P1), R5/R6 matrices over the 7 order routes, R9 on 3 new lists. Concurrency: 200 buyers on quantity 50 sold exactly 50 (150 got `sold_out`), then 50 concurrent pays gave 50 tickets and 50 ledger rows; 50 same-key creates gave one order; 50 concurrent pays of one order gave one 200 and one ledger row; pay/cancel/decline races and a mixed multi-line buy/pay/cancel run all green. `reconcile.sql` returned 0 rows after every concurrency test and on the final DB. Tests passed on first run, so the suite caught no app bugs this phase. No errors or secrets in logs. |
| PA Teams (Addendum A) | 13:40 | Plan approved by the human with no changes, then built 13:20-13:35. Clean `down -v && up` healthy in 6 s. 118 passed, 2 skipped; docker tests (R2 restart, R3 env) 3 passed. New: TA1-TA18, R5/R6 matrices over the 7 team routes, R9 on both team lists (101 items). Concurrency: 4 rounds of 25 simultaneous A-under-B/B-under-A pairs gave exactly one 200 and one `team_cycle` per pair; 17 three-way cycles; 25 depth races (exactly one winner, loser `team_too_deep`); a 50-move random storm left the tree acyclic and at most 5 deep. `reconcile.sql` (now with team depth checks) returned 0 rows. Existing 93 tests stayed green. Tests passed on first run, so the suite caught no app bugs this phase. No errors or secrets in logs. |
| P3 Money + queue | 14:14 | Clean `down -v && up` healthy in 8 s. 153 passed, 2 skipped; docker tests (R2 restart, R3 env) 2 passed. New (35 tests, one test-writer run): F1-F6, ledger half of F7, L1-L3, W1-W6, E9, E17-E19, C1-C3, TA19, TA20, TA12 P3 extension, TA23-TA25 (PA open items), R5/R6 matrices over the 7 P3 routes, R9 on the ledger (101 entries). Concurrency: 4 bursts of 51-70 mixed buy/pay/refund/cancel/event-cancel requests over 3 events, a 50-way same-key refund race (one refund, one ledger entry), overlapping-refund races, 30 waitlist joins then 3 waves of 50 releases (one promotion per unit, nobody twice), 50 same-code check-ins (exactly one 200). `reconcile.sql` (now with P-8, `refunded_cents`, refund/ledger, order-status and cancelled-event checks) returned 0 rows after every concurrency test, on the final DB and after restart. Migration 003 adds `tickets.refunded_cents` to prepare Addendum B. Refund 400-before-409 kept per the spec over the P3 instruction (DECISIONS 88). Tests caught 1 app bug (below). No 500s or secrets in logs. |
| PB1 Fees and tax (Addendum B) | 14:43 | Plan approved by the human with 2 changes (below). Clean `down -v && up` healthy. 162 passed, 2 skipped. New: FT1-FT9 (9 tests in `test_fees_tax.py`, incl. exact-half rounding 136.5 -> 137 and per-ticket rounding 3 x 137 = 411). Existing tests updated only where Addendum B changes the contract: exact key sets in conftest gained the new fields, item/summary literals gained zero fees and tax, and the pagination int check allows `refunded_cents: null` on live tickets. Migration 004. `reconcile.sql` gained 4 pricing checks, 0 rows. No secrets in logs. |
| PB2 Promo codes (Addendum B) | 15:00 | Clean `down -v && up` healthy. 176 passed, 2 skipped. New (14 tests): PC1-PC9, plus R5/R6/team-visibility matrices for the 3 promo routes and R9 on the promo list. Concurrency: 55 users on a max-5 code gave exactly 5 orders (50 `promo_code_exhausted`); 3 users x 20 keys gave one order each (rest `promo_code_already_used`); 10 copies of one key replayed one 201; cancels and expiries raced against new orders never pushed redemptions above the max. Migration 005 (CHECK `redemptions <= max_redemptions` and a partial unique index on live redemptions per user as backstops). `reconcile.sql` gained 4 promo checks, 0 rows. Tests caught 2 app bugs (below). No 500s or secrets in logs. |
| PB3 Transfers (Addendum B) | 15:15 | Clean `down -v && up` healthy. 187 passed, 2 skipped. New (11 tests): TR1-TR8 (TR6 covers both `GET /orders/{id}` and `GET /me/orders`), R5/R6 matrices for the 2 ticket routes. Concurrency: 50 rounds each of transfer vs old-code check-in (32 transfer wins / 18 check-in wins), transfer vs refund (48 / 2), transfer vs transfer (25 / 25), all with exactly one winner and the loser failing as if the winner had already happened; 50 parallel transfers of one ticket gave one 200. Migration 006. One-line `app/webhooks/outbox.py` change (`ticket.transferred` in `EVENT_TYPES`, approved by the human, merge item). `reconcile.sql` 0 rows. Tests passed on first run. No 500s or secrets in logs. |
| PB4 Reserved seats (Addendum B) | 15:40 | Codex builder; clean `docker compose down -v && docker compose up -d --build`; full `BASE_URL=http://localhost:8080 pytest tests -q`: 223 passed, 2 Docker-only skipped in 130.27 s. 36 new cases cover ST1–ST9, public seat-map scoping/pagination, immutable labels, atomic mixed orders, idempotency, transferred ticket seats, promo/fee/tax pricing, refund/expiry/cancel releases, free and paid waitlist promotion, and event cancellation. ST9: 25 overlapping pairs each for paid/free types, opposite seat order, plus 50 callers claiming one seat; one winner per overlapping pair/seat, no duplicates, 500s or timeouts. Migration 007 adopted from the draft; decisions 115–124; PLAN traceability linked to tests. Five seat reconciliation checks; zero rows. App logs (24 lines) had no errors, 500s or secrets; generated DB/cursor secrets checked without printing. Existing test changes only extend response shapes required by B. Codex review caught non-ASCII case-normalization aliasing before submission; ASCII validation precedes uppercasing, with a regression case. P4 attendee/CSV integration remains in the plan merge items. Committed and pushed `7a14e40` (`PB4: reserved seats, gate green`); this entry appended after push per CLAUDE.md. |
| P4 Edge | | |
| P5 Hardening | | |
| P6 Ship | | |

## Bugs caught before submission
| Time | Caught by (tests / security-reviewer / Codex / Schemathesis / load) | Bug | Fix |
|---|---|---|---|
| 12:37 | Codex | [medium] Login rate limit bypassable by concurrent guesses (30 parallel wrong logins all got 401) | Per-email `pg_advisory_xact_lock` held through count, verify and write; `test_login_rate_limit_concurrent` |
| 12:37 | Codex | [medium] Validation errors echoed unknown JSON key names (10 KB key reflected) | Messages name only declared schema fields, capped; `test_validation_does_not_echo_field_names` |
| 12:37 | Codex | [medium] Fabricated cursors (`[1]`, huge seq) accepted | HMAC-signed cursors under a persistent generated secret; `test_fabricated_cursor_rejected` |
| 12:37 | Codex | [low] `limit=0000000` clamped to 100 instead of 400 | Strip leading zeros before bounds; `test_limit_zero_padded` |
| 12:37 | Codex | [medium] Trailing slash gave 307 with no error envelope | `redirect_slashes=False`; `test_trailing_slash_no_redirect` |
| 12:37 | Codex | [medium] Hardcoded default DB password in compose | `init` service generates secrets into a volume, `POSTGRES_PASSWORD_FILE` + app file read; `test_no_hardcoded_db_credentials` |
| 14:10 | tests | [TA25] Event create/PATCH semantic 400s (unknown timezone, DST gap, end before start) ran after the team permission check, so staff got 403 instead of 400 (decision 86) | Resolve times / merge the PATCH in the route before the `team_id` lookup and rights; `test_event_body_400_before_team_403` |
| 14:40 | reconcile | New PB1 check used a row comparison against a 2-column subquery (`IS DISTINCT FROM (SELECT a, b ...)`), a SQL error that failed every concurrency test's reconcile | Rewrote as a `CROSS JOIN LATERAL`; no app change |
| 15:00 | tests | [PC2] Promo `code` "ABCD\n" passed the `^...$` regex (Python's `$` matches before a final newline) and failed in the DB CHECK: a 500 | `\A...\Z` anchors on the promo regex and on every other regex in the app (dates, cursors, limit, Idempotency-Key, email, slug) |
| 15:00 | tests | [PC3] Promo PATCH `{}` on a cancelled event returned 200 instead of 409 `event_cancelled` (DECISIONS 95) | The no-op path goes through the service, which checks the event first |
| 12:12 | tests | test-writer's `test_me` sent `Authorization: Bearer ` (trailing space); httpx refuses to send it, so the case could never run | Removed that one case from the test (same as the `Bearer` case after header whitespace stripping); no app change |

## Human overrides of the AI
| Time | AI proposed | I decided | Why |
|---|---|---|---|
| 11:41 | Paginate on (created_at, id) | Paginate on seq bigserial | Rows in one transaction share now(), so order inside a batch would be random |
| 11:41 | Rate limit at the 12th attempt | Block the 11th attempt | Closer to the literal spec wording |
| 14:20 | PB plan: `GET /me/orders` returns order objects without tickets | `/me/orders` items also carry tickets, with `code` omitted on tickets someone else holds (TR6) | B.md says `/me/orders` still shows the buyer every ticket of their order, but without the code |
| 14:20 | PB plan: security-reviewer subagent after PB4 | Skipped; Codex does the security review | Avoid a duplicate review |
| 14:30 | Leave `app/webhooks` untouched; `emit("ticket.transferred")` would raise | Add one line to `outbox.EVENT_TYPES` (AI's recommended option) | Transfers fire their webhook from PB3 on; trivial merge |
| 15:15 | Claude builds PB4 (reserved seats) after PB3 | Stop after PB3; Codex builds PB4 from `docs/plans/PB.md` | Human's call on splitting the work |

## Addenda
| Addendum | Arrived | Implemented | Minutes | Tests added |
|---|---|---|---|---|
| B: Promo codes, transfers, seats and fees | during P3 (saved to `docs/addenda/B.md`) | PB1 fees and tax 14:43, PB2 promo codes 15:00, PB3 transfers 15:15, PB4 reserved seats 15:40 (plan 14:00-14:26); Addendum B slices complete, P4 merge items documented | PB4 completed 15:40 by Codex; final full suite 130.27 s | 70 (FT1-FT9, PC1-PC9, TR1-TR8, ST1-ST9 + security/concurrency matrices) |
| A: Teams | 12:58 (during the P2 gate run) | 13:40 (gate green; plan 13:00-13:15, build 13:20-13:35) | 42 | 25 (13 contract, 6 visibility/security incl. R5/R6 team matrices, 3 concurrency, 3 pagination) |

## Final numbers (fill at P6)
- Spec rules with a test: __ / __
- Security findings fixed: critical __, high __, medium __, low __
- Concurrency: __ parallel buyers on quantity __ sold exactly __
- p95 latency at 50 clients: __ ms
- Schemathesis server errors: __
2026-12-05 P4: security review caught per-operation HTTPX timeout allowing slow headers to exceed the required 5s; replaced with an absolute DNS/network deadline.
2026-12-05 P4: tightened allowlist matching to case-fold only (trailing dots no longer exempt another hostname).
2026-12-05 P4: focused attendee/cover/import-race and SSRF-DNS checks passed 14 tests; all-status export test blocked by missing P3 check-in route (404). No P3 code modified.
2026-12-05 P4: stable full-container run: 167 passed, 3 failed, 3 skipped (202.39s). Two failures stop at absent P3 check-in route; third used a pre-correction collected unit fixture (raw HMAC digest argument). Targeted corrected SSRF/pinning/deadline rerun: six passed. Existing concurrency suite passed. Tests were not weakened.
2026-12-05 P4: fixed plain-staff webhook DELETE/deliveries priority (existing in-org resource must produce 403; other leads' webhooks remain 404).
2026-12-05 P4: final focused security + isolated app restart run: 7 passed in 41.60s, including durable stable-id retries across restart. Full P4 gate remains pending P3 integration (all-status CSV and all-five-event triggers); branch intentionally leaves P3 stubs untouched.

Historical P4-branch gate placeholder preserved during P3 merge:
| P3 Money + queue | | |

2026-12-05 P4 integration: merged origin/master into p4-edge, retaining both append-only histories and master's P3 modules verbatim. Rebuilt isolated stack on port 8081. Both previously blocked check-in-dependent P4 tests passed (2 passed in 1.32s).
2026-12-05 P4 integration gate green: 206 passed, 3 Docker tests skipped in 277.27s; separate GATEHOUSE_DOCKER_TESTS=1 run passed all 3 in 50.42s (209 total). Includes both formerly blocked check-in tests and focused F7 refund webhook replay/failure coverage. Reconcile returned zero rows. No P4 app fixes required after merge; protected P3 modules match origin/master.

Historical P4-branch Addendum B status preserved during the master merge:
| B: Promo codes, transfers, seats and fees | during P3 (saved to `docs/addenda/B.md`) | not yet: P3 prepared it with per-ticket `refunded_cents` (migration 003, DECISIONS 87) | | |


## P4 + Addendum B merge gate — 2026-12-05 15:51 EST

- Merged `origin/p4-edge` (`c083df4`) into master (`ec19844`), retained both append-only histories, every serializer function, unique decision numbering, master's protected modules and seat code, `ticket.transferred` in the outbox, and `${APP_PORT:-8080}:8080`.
- Implemented all four PB merge items: transfer subscriptions/payload/lead filtering; seated import row errors and zero-cost unseated comps through inventory; shared ticket columns/current holder/seat on attendees; seven-column seat CSV export with code privacy and safe cells. Decisions 125–129 and MB1–MB4 traceability added.
- Clean gate: `docker compose down -v && docker compose up -d --build` with `WEBHOOK_ALLOWED_HOSTS=host.docker.internal` for the existing local webhook receiver tests. Full `BASE_URL=http://localhost:8080 pytest tests -q`: **285 passed, 3 Docker-only skipped in 225.80 s**. Nine new integration/security regressions; existing P4 CSV assertions changed only to the Addendum B seven-column schema, preserving safety assertions.
- Final `scripts/reconcile.sql`: **zero rows**. App logs: 25 lines, no errors, 500s or secrets; generated DB/cursor credentials checked without displaying them. The callback-query-token regression confirms successful delivery without credential logging.
- Codex review caught HTTPX INFO request logs containing full callback URLs, which could expose query credentials. Suppressed HTTPX informational logging and added `test_webhook_query_token_absent_from_logs`; app fixed, no test weakened.
- Committed and pushed `ef79ba6` as `merge: P4 + Addendum B merge items, gate green`. This gate entry was appended after push per CLAUDE.md. Pre-existing `docs/plans/pb4-draft/` files remain untouched and untracked.

## Final review fixes gate — 2026-12-05 17:00 EST

- Fixed 10 of the 11 open findings from the final review of `e0409bf` (all but the README/HARNESS one, which is owned by the docs agent). Each has a regression test that failed on the old code (8 new tests, verified against a rebuilt pre-fix container) and passes now. Decisions 86 (revised), 96 (updated), and 130 to 136.
- Bugs caught by Codex review, one line each:
  - Checkout used the unlocked `max_per_order` with the locked (newer) price; it now re-checks the limit on the locked row (`test_checkout_rechecks_max_per_order_under_lock`).
  - `reconcile.sql` overflowed `integer` on a valid 2.2-billion-cent order; quantities are now cast to bigint before multiplying.
  - A 131,073-character CSV field rejected the whole import; the parser field limit is now the 1 MiB file cap.
  - Unknown body `team_id` with an invalid time zone gave 400 instead of 404; field semantics now come after the team 404/403 (human-directed order: shape 400 > team 404 > team 403 > semantic 400).
  - Promo `ticket_type_ids` capped at 100, amount capped at 100,000,000, `max_redemptions` capped at 1e9, order `promo_code` capped at 200 characters: all removed (bigint storage, migration 011).
  - Year-999 timestamps lost their leading zero (`strftime`); now `isoformat`.
  - `test_env_override` restored an empty `WEBHOOK_ALLOWED_HOSTS`, breaking later webhook tests; it now snapshots and restores every compose passthrough variable.
- Tests changed because they contradicted the spec (logged in DECISIONS 86, 131): TA25 in `test_team_visibility_p3.py` (old body-before-team order) and the amount cap in `test_promo_codes.py`.
- Clean gate: `docker compose down -v && docker compose up -d --build` with `WEBHOOK_ALLOWED_HOSTS=host.docker.internal`. Full suite: **293 passed, 4 Docker-only skipped in 340.11 s**. `GATEHOUSE_DOCKER_TESTS=1 -m docker`: **4 passed in 78.87 s**. Runtime, webhook log-privacy and webhook tests in one Docker-enabled run: **44 passed in 163.16 s**, allowlist still `host.docker.internal` afterwards.
- `scripts/reconcile.sql` with ON_ERROR_STOP: **zero rows**, including the high-value order. App logs (54 lines; the Docker tests recreate the container, so the window covers the last start): no errors, 500s, cards, passwords, tokens or generated secrets.
- Committed and pushed `8e146ae` as `review: fix final findings, gate green`.
