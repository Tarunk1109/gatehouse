# Harness log

Append one line per event as it happens. This feeds the Harness Engineering Report in HARNESS.md.

## Gates
| Phase | Gate passed at | Notes |
|---|---|---|
| P0 Foundation | 12:12 | Clean `down -v && up` healthy in 7 s. 24/24 tests green (22 contract/security + R2 restart, R3 env override). Malformed JSON, unknown route, wrong method, NUL byte, lone surrogate, 2 MB body all give enveloped 4xx. `ORDER_HOLD_SECONDS=2` confirmed in app settings. No secrets in logs. |
| P1 Tenancy + catalogue | | |
| P2 Orders core | | |
| P3 Money + queue | | |
| P4 Edge | | |
| P5 Hardening | | |
| P6 Ship | | |

## Bugs caught before submission
| Time | Caught by (tests / security-reviewer / Codex / Schemathesis / load) | Bug | Fix |
|---|---|---|---|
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
