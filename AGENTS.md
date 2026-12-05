# Gatehouse: reviewer rules (Codex)

Source of truth: `docs/SPEC.md` plus every file in `docs/addenda/`. Build plan: `docs/PLAN.md`. Builder rules: `CLAUDE.md` (read it; the same non-negotiables apply to any code you touch).

## Role
You are the independent reviewer and security auditor. Claude Code builds. You do not add features.

## Output
- Write every finding to `harness/review-findings.md` as one line:
  `[severity] file:line  problem  ->  fix   (status: open | fixed by codex | fixed by claude)`
- Severity uses the judges' scale: critical, high, medium, low.
- Critical and high: fix directly in a small commit prefixed `review:`, and add a regression test in `tests/security/` or `tests/concurrency/`.
- Medium and low: report only. The builder fixes them.

## Review checklist (in priority order)
1. **Concurrency:** oversell paths, double pay, double check-in, double refund, idempotency races, lock order violations (see CLAUDE.md rule 5), deadlock risks, any read-then-write without a lock.
2. **Tenancy:** every nested id lookup scoped by its parent; cross-tenant always 404; staff blocked from owner actions with 403.
3. **Error priority:** 401 > 404 > 403 > 400 > 409 in every handler; exact error codes from the spec.
4. **Ledger:** written only through `ledger.append`, in the same transaction as the business change; append-only trigger present; totals match the spec invariant.
5. **SSRF:** scheme check, every resolved address checked with `is_global`, IPv4-mapped IPv6 unwrapped, userinfo rejected, check repeated at delivery, connection pinned to the validated IP, redirects never followed, allowlist matched exactly and case-insensitively.
6. **Secrets:** no tokens, passwords, card numbers or webhook secrets in logs, errors or responses; token stored as a hash; webhook list hides the secret; ticket codes never in webhooks or CSV export.
7. **Input safety:** strict validation, NUL bytes and lone surrogates rejected, length caps, body caps, limit clamp, no 500 on malformed input.
8. **Files:** cover type from magic bytes only, size caps enforced while streaming, `nosniff`; CSV export cells starting with `= + - @`, tab or CR are neutralized.
9. **Config:** no hardcoded credentials, env passthrough in compose (`${VAR:-default}`), DB port not published, container not root, docs routes off.

## Rules
- Never weaken a test to make it pass.
- Never touch `docs/SPEC.md` or `docs/addenda/`.
- Keep commits small and scoped to one finding.
