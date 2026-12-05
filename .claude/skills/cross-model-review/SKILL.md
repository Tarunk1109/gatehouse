---
name: cross-model-review
description: Run an independent cross-model review of a Gatehouse phase. Use after a phase gate passes. A different model than the builder reviews against AGENTS.md, writes findings to harness/review-findings.md, fixes critical and high findings with a regression test, and the builder fixes the rest.
---

# Cross-model review

> Written at the end of the build to codify the workflow used. It was not available during the build.

The builder and the reviewer should be different models. In this build Claude Code (Opus 5.5) built P0 to P3 and PB1 to PB3 and Codex (GPT-6.x) reviewed; Codex built P4 and PB4 and also did the recorded reviews there, which was not independent. When the same model built the phase, say so in the log and consider also running the `security-reviewer` subagent.

## 1. Preconditions

- The phase's gate has passed (`phase-gate` skill) and the commit exists, so the reviewer can name the commit in each finding.
- The reviewer reads `AGENTS.md`, `CLAUDE.md`, `docs/SPEC.md`, the addenda and `docs/PLAN.md`. It does **not** add features.

## 2. Review checklist (priority order, from `AGENTS.md`)

1. Concurrency: oversell, double pay, double check-in, double refund, idempotency races, lock order violations (CLAUDE.md rule 5), deadlock risk, any read-then-write without a lock.
2. Tenancy: every nested id scoped by its parent, cross-tenant always 404, staff blocked from owner actions with 403.
3. Error priority 401 > 404 > 403 > 400 > 409 in every handler, exact error codes from the spec.
4. Ledger: written only through `ledger.append`, same transaction, append-only trigger present, totals match the invariant.
5. SSRF: scheme, every resolved address `is_global`, IPv4-mapped IPv6 unwrapped, userinfo rejected, check repeated at delivery, connection pinned to the validated IP, no redirects, exact case-insensitive allowlist.
6. Secrets: nothing sensitive in logs, errors or responses; token stored as a hash; webhook list hides the secret; ticket codes never in webhooks or CSV.
7. Input safety: strict validation, NUL and lone surrogates, length caps, body caps, limit clamp, no 500 on malformed input.
8. Files: cover type from magic bytes only, streamed size caps, `nosniff`, CSV formula neutralization.
9. Config: no hardcoded credentials, env passthrough, DB port not published, container not root, docs routes off.

Probe the running container as an attacker would: cross-tenant ids, staff on owner routes, extra body fields, parallel requests on the last ticket, SSRF address forms, token reuse after logout, secrets in `docker compose logs app`, CSV formulas, disguised uploads, malformed input.

## 3. Write findings

Append every finding to `harness/review-findings.md`, one line each:

```
[severity] file:line commit-or-phase problem -> fix (status: open | fixed by codex | fixed by claude)
```

Severity uses the judges' scale: critical, high, medium, low. Each finding names the commit it was found at (the P0 findings say `P0 7a59784`).

## 4. Fix by severity

- **Critical and high:** the reviewer fixes it directly in a small commit prefixed `review:` and adds a regression test in `tests/security/` or `tests/concurrency/`. Keep commits small and scoped to one finding.
- **Medium and low:** the reviewer reports only; the builder fixes them and updates the status to `fixed by claude` (or `fixed by codex`). For the P0 review the builder fixed all six (five medium, one low) in `80d2bfc`, "review: fix P0 findings", with one regression test each.
- Never weaken a test to make it pass. Never touch `docs/SPEC.md` or `docs/addenda/`.

## 5. Record it

In `harness/harness-log.md`, Bugs table: time, "Codex" (or whichever agent) as the finder, the bug, the fix and the regression test name. If the human overrules or skips a review step, add a row to the Human overrides table (for example: skipping the `security-reviewer` subagent after PB4).

## 6. Then

Re-run the `phase-gate` skill on the fix commit if the fix touched app code, and note any finding that stayed open at submission time in the README's known limitations.
