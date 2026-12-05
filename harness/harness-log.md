# Harness log

Append one line per event as it happens. This feeds the Harness Engineering Report in HARNESS.md.

## Gates
| Phase | Gate passed at | Notes |
|---|---|---|
| P0 Foundation | 12:12 | Clean `down -v && up` healthy in 7 s. 24/24 tests green (22 contract/security + R2 restart, R3 env override). Malformed JSON, unknown route, wrong method, NUL byte, lone surrogate, 2 MB body all give enveloped 4xx. `ORDER_HOLD_SECONDS=2` confirmed in app settings. No secrets in logs. |
| P1 Tenancy + catalogue | 12:31 | Clean `down -v && up` healthy in 2 s. 53 passed, 2 skipped (docker-only). New: O1-O8, E1-E8, E10-E13, E15 (no-orders part), R5 priority matrix and R6 cross-tenant matrix over all 14 P1 org routes plus public, R7, R9 on 4 lists at 101 items. Mutual-demotion race: 10 rounds per run plus 50-owner mass self-demotion, all green. E14/E16 moved to P2 (DECISIONS P-3). Tests passed on first run, so the suite caught no app bugs this phase. No errors or secrets in logs. |
| P2 Orders core | 12:59 | Clean `down -v && up` healthy in 6 s. 93 passed, 2 skipped; docker tests (R2 restart, R3 env) 2 passed. New: D1-D17, D19-D25, E14-E16 (moved from P1), R5/R6 matrices over the 7 order routes, R9 on 3 new lists. Concurrency: 200 buyers on quantity 50 sold exactly 50 (150 got `sold_out`), then 50 concurrent pays gave 50 tickets and 50 ledger rows; 50 same-key creates gave one order; 50 concurrent pays of one order gave one 200 and one ledger row; pay/cancel/decline races and a mixed multi-line buy/pay/cancel run all green. `reconcile.sql` returned 0 rows after every concurrency test and on the final DB. Tests passed on first run, so the suite caught no app bugs this phase. No errors or secrets in logs. |
| PA Teams (Addendum A) | 13:40 | Plan approved by the human with no changes, then built 13:20-13:35. Clean `down -v && up` healthy in 6 s. 118 passed, 2 skipped; docker tests (R2 restart, R3 env) 3 passed. New: TA1-TA18, R5/R6 matrices over the 7 team routes, R9 on both team lists (101 items). Concurrency: 4 rounds of 25 simultaneous A-under-B/B-under-A pairs gave exactly one 200 and one `team_cycle` per pair; 17 three-way cycles; 25 depth races (exactly one winner, loser `team_too_deep`); a 50-move random storm left the tree acyclic and at most 5 deep. `reconcile.sql` (now with team depth checks) returned 0 rows. Existing 93 tests stayed green. Tests passed on first run, so the suite caught no app bugs this phase. No errors or secrets in logs. |
| P3 Money + queue | | |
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
| 12:12 | tests | test-writer's `test_me` sent `Authorization: Bearer ` (trailing space); httpx refuses to send it, so the case could never run | Removed that one case from the test (same as the `Bearer` case after header whitespace stripping); no app change |

## Human overrides of the AI
| Time | AI proposed | I decided | Why |
|---|---|---|---|
| 11:41 | Paginate on (created_at, id) | Paginate on seq bigserial | Rows in one transaction share now(), so order inside a batch would be random |
| 11:41 | Rate limit at the 12th attempt | Block the 11th attempt | Closer to the literal spec wording |

## Addenda
| Addendum | Arrived | Implemented | Minutes | Tests added |
|---|---|---|---|---|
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
