# Harness log

Append one line per event as it happens. This feeds the Harness Engineering Report in HARNESS.md.

## Gates
| Phase | Gate passed at | Notes |
|---|---|---|
| P0 Foundation | 12:12 | Clean `down -v && up` healthy in 7 s. 24/24 tests green (22 contract/security + R2 restart, R3 env override). Malformed JSON, unknown route, wrong method, NUL byte, lone surrogate, 2 MB body all give enveloped 4xx. `ORDER_HOLD_SECONDS=2` confirmed in app settings. No secrets in logs. |
| P1 Tenancy + catalogue | 12:31 | Clean `down -v && up` healthy in 2 s. 53 passed, 2 skipped (docker-only). New: O1-O8, E1-E8, E10-E13, E15 (no-orders part), R5 priority matrix and R6 cross-tenant matrix over all 14 P1 org routes plus public, R7, R9 on 4 lists at 101 items. Mutual-demotion race: 10 rounds per run plus 50-owner mass self-demotion, all green. E14/E16 moved to P2 (DECISIONS P-3). Tests passed on first run, so the suite caught no app bugs this phase. No errors or secrets in logs. |
| P2 Orders core | | |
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

## Final numbers (fill at P6)
- Spec rules with a test: __ / __
- Security findings fixed: critical __, high __, medium __, low __
- Concurrency: __ parallel buyers on quantity __ sold exactly __
- p95 latency at 50 clients: __ ms
- Schemathesis server errors: __
