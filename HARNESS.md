# Gatehouse harness report

Built by Tarun Karnati (github.com/Tarunk1109)

How Gatehouse was built with coding agents on Saturday, December 5, 2026: who did what, which guides and sensors kept the agents on the spec, how long each phase took, what went wrong, and how to reuse the setup. Everything here comes from the git log, [`harness/harness-log.md`](harness/harness-log.md), [`harness/review-findings.md`](harness/review-findings.md), [`DECISIONS.md`](DECISIONS.md), the test files and the files named below. Missing historical telemetry is identified explicitly; current P5 measurements are linked below.

The build history below describes `master` through `e0409bf` (15:53 EST).
The final review-fix gate is recorded at `8e146ae`; P5 was subsequently measured
on `master` starting from `71cd8e1`. The Fable review fixes and their gate
(17:38 EST) follow `17d61db`; the contract audit fixes and their gate (18:16 EST)
follow `c8b46aa`. P6 remains a separate ship gate.

## Final numbers

- **Tests:** 267 test functions in 44 files (contract 191 in 21, security 59 in
  14, concurrency 17 in 9), **352 collected cases**.
- **Final gate (18:10 to 18:16 EST):** clean `docker compose down -v` rebuild,
  `GATEHOUSE_DOCKER_TESTS=1`, **351 passed, 1 skipped in 397.68 s** (the skip is
  the docs-enabled-only check; the stack ran with docs off). `reconcile.sql`
  **zero rows**; app logs **14 lines, 0 errors, 0 known-secret matches**.
- **Review rounds:** **11 findings from Astra** (6 medium, 5 low) and **6 from
  Fable** (1 medium, 5 low), **all 17 fixed**, 0 critical or high. A final
  contract audit (`harness/contract-audit.md`) led to 4 more fixes: no `code` in
  the transfer response, the literal login limit, refund ticket checks on
  refunded orders, and an unquoted CSV header.

## Final P5 measurements

The HTTP seed and independent database counts confirmed **100 events, 10,000
tickets and 5,000 ledger entries** in one org. Fifty concurrent clients for
60 seconds completed **25,240 requests, zero errors, 420.67 requests/s**.
Per-route p95 in milliseconds: public event list **161.07**, public detail
**171.60**, order detail **218.69**, org orders **208.55**, attendees **199.24**,
ledger **220.10**, order creation **327.86**. Every route is below 500 ms;
no index or query changes were needed. Lists used their default limit, clients
followed cursors and order creation used fresh keys and positive prices.

Schemathesis 4.35.0: **3,570/3,570 cases passed across 57 operations**, plus
**3,386/3,386 across 46 operations with a real token and live resource IDs**;
**0 server errors**. The first run initially failed to load a usable schema:
root URL 404, existing API-prefixed schema zero operations. A docs-only repair
exposes both schema URLs only under `ENABLE_DOCS=1`, without attaching FastAPI
validation to handlers. The unauthenticated run warns about 50 auth-gated and
3 missing-data operations; the authenticated run excludes 11 destructive or
unseeded-ID operations and still has 5 missing-data warnings. Neither is
claimed as exhaustive service-state fuzz coverage.

Semgrep 1.188.0: **290 rules, 73 app files, 0 findings, 0 errors**.
Gitleaks 8.30.1: **18 non-merge commits across all available refs, 0 findings**.
The P5 read-only `security-reviewer` pass found **0 new findings and 0
high/critical blockers** in the measurement scripts, schema gating and new
tests. It notes that malformed-input tests cover five authenticated routes
and PAN persistence checks cover related payment rows, not every possible
endpoint or storage location. No cross-model independence is claimed.
The initial full-suite run stopped after **93 passed, 1 failed, 205.15 s** on
an owner-race test whose client barrier did not guarantee overlapping
authorization. Its replacement adds a database lock fence and retains exact
200/409 and sole-owner assertions; it does not change application permissions.
Raw evidence, commands and scope: [`harness/measurements/`](harness/measurements/).

Final regression gate completed **17:06 EST**: **302 passed, 1 mode-specific
skip in 366.81 s** on an isolated fresh Compose project, including all **5
Docker lifecycle tests**. The complementary disabled-docs test passed in
**0.07 s**; both databases reconcile to **zero rows**. Current inventory:
**250 test functions / 41 files / 303 cases**; traceability **159 exact + 15
alias test links + 2 tool rows = 176/176 mapped rules**. The main stack was
restored to docs-disabled mode. The gate's post-recreation logs had **14 lines,
0 errors, 0 known-secret matches**.

## Contents

[Agent setup and roles](#agent-setup-and-roles) · [Where the harness files live](#where-the-harness-files-live) · [Guides, sensors and the loop](#guides-sensors-and-the-loop) · [Timeline](#timeline) · [Gate table](#gate-table) · [Addenda](#how-each-addendum-was-handled) · [Bugs caught](#bugs-caught-before-submission) · [Cross-model review](#cross-model-review-findings-and-fixes) · [Human overrides](#human-overrides) · [Token and budget management](#token-and-budget-management) · [Lessons learned](#lessons-learned) · [Reuse](#how-to-reuse-this-harness)

## Agent setup and roles

| Role | Agent | What it did | Record |
|---|---|---|---|
| Planner | Fable 5.2 | Produced `docs/PLAN.md` (schema, phases, edge cases, traceability matrix). Per the human's account; the repo does not record which model wrote it. | `docs/PLAN.md` |
| Builder, core | Claude Code with Opus 5.5 | Built P0, P1, P2, PA (Addendum A), P3, PB1, PB2 and PB3 on `master`, and fixed review findings. | harness log "Claude builds"; commits `7a59784` to `da41928` |
| Builder, edge and seats | Codex with GPT-6.x (exact variant not recorded) | Built P4 (webhooks, attendees, covers) on branch `p4-edge`, and PB4 (reserved seats) on `master` from `docs/plans/PB.md`. | `aa60f80`, `7a14e40`; harness log |
| Independent reviewer | Codex with GPT-6.x | Reviewed P0 (six findings), and did the reviews the log records for PB4 and the P4 + B merge, which it also built. | `harness/review-findings.md`, harness log |
| Test writer | `test-writer` subagent (Claude Code; model not recorded) | Wrote black-box tests from the spec and the matrix without reading `app/`. The log records "one test-writer run" for P3. It does not record one for P4 or PB4. | `.claude/agents/test-writer.md` |
| Security reviewer | `security-reviewer` subagent (Claude Code) | Defined as a read-only attacker after each gate. No output is recorded in `harness/review-findings.md`, and the human skipped it after PB4. | `.claude/agents/security-reviewer.md` |
| Documentation | Cursor | Wrote this documentation set (README, ARCHITECTURE, SECURITY, TESTING, API, HARNESS, the DECISIONS table of contents, the skills). | commit "docs: full documentation set" |
| Human | The repo owner (git author `Tarunk1109`) | Approved plans, decided splits, overruled agents. | harness log "Human overrides" |

Git authorship does not separate agents: every commit is by one author, so attribution above comes from the harness log, the commit messages and the human's account.

The two builders were separated by branch and file ownership. P4 (`app/webhooks/`, `app/attendees/`, `app/covers/`) was built on `p4-edge` against P2 and PA with P3 stubs, then merged into `master`. PLAN section 1 froze `migrations/001`, `core/*`, `main.py` and `worker/loop.py` after P0 and froze the signatures of `emit`, `inventory.reserve/release/promote` and `ledger.append`. One frozen contract still changed: `emit()` gained a required `event_id=` keyword for Addendum A (DECISIONS P-5).

## Where the harness files live

| File or folder | Purpose |
|---|---|
| `CLAUDE.md` | Builder rules for Claude Code: pipeline order, lock order, single writers, commands, workflow, what to log |
| `AGENTS.md` | Reviewer rules for Codex: finding format, severity, review checklist in priority order |
| `.claude/agents/test-writer.md`, `.claude/agents/security-reviewer.md` | Subagent definitions |
| `.claude/skills/phase-gate/`, `addendum-intake/`, `cross-model-review/` | Skills that codify the workflow. **Written at the end** (see below). |
| `docs/SPEC.md`, `docs/addenda/A.md`, `docs/addenda/B.md` | Source of truth |
| `docs/PLAN.md` | Build plan, traceability matrix (176 rows), Addendum A and B contracts |
| `docs/plans/PA.md`, `docs/plans/PB.md` | Per-addendum plans, approved by the human before building |
| `DECISIONS.md` | Every judgment call (129 numbered decisions plus 10 plan conflicts, P-1 to P-10) |
| `harness/harness-log.md` | Gate times, bugs, overrides, addenda timing |
| `harness/review-findings.md` | Reviewer findings, one line each |
| `scripts/reconcile.sql` | The independent invariant check run after every concurrency test |
| `tests/` | The suite (see [`docs/TESTING.md`](docs/TESTING.md)) |

The skills in `.claude/skills/` were **written at the end of the build, not before it**. The workflow they describe was done by hand from `CLAUDE.md`, `AGENTS.md` and the plan files during the day. They record what we actually did; they did not drive it. `docs/plans/pb4-draft/` is untracked scratch from the PB4 hand-off and is not part of the repo.

## Guides, sensors and the loop

### enforced guides

The original build used the written guides below. The following enforcement was
added afterwards in the harness CI/hooks change:

- [`.claude/settings.json`](.claude/settings.json) registers a `PreToolUse`
  command for Claude Code's `Edit`, `Write`, `MultiEdit` and `NotebookEdit`
  tools. [`scripts/claude_hooks.py`](scripts/claude_hooks.py) rejects writes to
  `docs/SPEC.md`, `docs/addenda` and every descendant, including normalized
  relative paths, multi-edit inputs and symlink aliases. Exit 2 blocks the edit.
  This protects those native tools; it is not a filesystem sandbox for shell
  commands or an external editor.
- Its `Stop` hook runs five fast HTTP smoke checks: health, register, login
  shape, logout revocation and `/me`. It uses `.venv/bin/python` when available,
  otherwise the hook's Python, with the installed pytest/dev dependencies and
  `BASE_URL` (default `http://localhost:8080`). Failures or a 100-second timeout
  block stopping with exit 2. `stop_hook_active` prevents recursive Stop loops.
  These checks do not invoke Docker, restart services or run concurrency tests.
  An already-running API is required; the hook never starts it.
- [Push CI](.github/workflows/ci.yml) runs real gitleaks and Semgrep before
  building the container, then the full pytest suite (including concurrency
  and Docker lifecycle checks), followed by an invariant audit that fails on
  either SQL errors or nonempty results. CI always tears down its stack.
- [`scripts/traceability.py`](scripts/traceability.py) joins every matrix in
  `docs/PLAN.md` with pytest JUnit results and explicit historical P4 aliases.
  Every parameter must pass; skipped or absent cases are not called successes.
  Tool-only rows are explicitly not evaluated from pytest. CI uploads its
  generated report and raw results; [`docs/TRACEABILITY.md`](docs/TRACEABILITY.md)
  records the specific source run used for the committed snapshot.

**Guides** are what the agents read before acting (feedforward):

| Guide | Effect |
|---|---|
| `docs/SPEC.md` and addenda, with the rule "the spec wins" | One source of truth; conflicts go to `DECISIONS.md` |
| `docs/PLAN.md` | Schema, lock order, request pipeline, edge cases, traceability matrix |
| `CLAUDE.md` non-negotiables (13 rules) | Pipeline order 401 > 404 > 403 > 400 > 409, parameterized SQL, single writers, lock order, DB clock, error envelope |
| `AGENTS.md` | Gives the reviewer a ranked checklist (concurrency, tenancy, error priority, ledger, SSRF, secrets, input, files, config) |
| Plan files `docs/plans/PA.md`, `PB.md` | A written, human-approved plan per addendum; also the hand-off to Codex for PB4 |
| Frozen contracts and single writers | Keep two builders from colliding |

**Sensors** are what told us when something was wrong (feedback):

| Sensor | What it caught |
|---|---|
| Blind black-box tests | Priority and spec edge cases (TA25, PC2, PC3) |
| `scripts/reconcile.sql` (30 checks) | Ledger and inventory drift after concurrency tests; also found a bug in its own new check (14:40) |
| Database CHECKs, unique indexes, trigger | Backstops that make oversell, double pay and double redemption impossible even with a code bug |
| Codex review (`AGENTS.md`) | Six P0 issues, plus later security findings |
| Clean-container gate (`down -v`, `up`, full suite) | Whether the real container boots and passes |
| `docker compose logs app` scan | Secrets and 500s in logs (checked at each gate entry) |
| `harness/harness-log.md` | Gate times, bugs and overrides, as a record |

**The loop** used for every phase and addendum slice:

```mermaid
flowchart TD
    Spec["Spec or addendum arrives"] --> Plan["Plan file (docs/plans/*.md)<br/>matrix rows, decisions, migration"]
    Plan --> Human{"Human approves?"}
    Human -->|"changes"| Plan
    Human -->|"approved"| Build["Builder codes the slice<br/>(Claude Code or Codex)"]
    Build --> Tests["Blind tests from the spec<br/>(test-writer)"]
    Tests --> Gate["Gate: down -v, up, health,<br/>full suite, reconcile.sql, logs"]
    Gate -->|"fail"| Fix["Fix the app, not the test"]
    Fix --> Gate
    Gate -->|"pass"| Review["Independent review<br/>(Codex, findings file)"]
    Review -->|"critical or high"| Fix
    Review --> Commit["Commit 'Pn: title, gate green', push"]
    Commit --> Log["Append gate entry to harness-log.md"]
    Log --> Spec
```

## Timeline

Commit times from `git log` (EST). Bars run from the previous commit to the phase's commit, so they show elapsed time between commits, not exact work start. Start times for P4 and the PB plan come from the harness log (the PB plan ran 14:00 to 14:26); P4's start is not recorded, so it appears as a milestone at its branch commit. The "start" commit is 12:01, so planning before it is not in the commit history.

```mermaid
gantt
    title Gatehouse build, December 5 2026 (commit times, EST)
    dateFormat HH:mm
    axisFormat %H:%M
    section Core (Claude Code, Opus 5.5)
    P0 foundation               :done, p0, 12:01, 12:12
    P1 tenancy and catalogue    :done, p1, 12:12, 12:32
    P0 review fixes (Codex)     :done, rv, 12:32, 12:38
    P2 orders core              :done, p2, 12:38, 13:00
    PA teams (Addendum A)       :done, pa, 13:00, 13:41
    P3 money and queue          :done, p3, 13:41, 14:14
    PB plan (Addendum B)        :done, pbp, 14:00, 14:26
    PB1 fees and tax            :done, pb1, 14:26, 14:44
    PB2 promo codes             :done, pb2, 14:44, 15:00
    PB3 transfers               :done, pb3, 15:00, 15:15
    section Edge and seats (Codex)
    P4 branch commit            :milestone, p4, 14:27, 0m
    P4 merge with master        :done, m1, 14:27, 14:38
    PB4 reserved seats          :done, pb4, 15:15, 15:40
    section Integration
    P4 + B merge items          :done, m2, 15:40, 15:52
    Merge gate logged           :milestone, lg, 15:53, 0m
```

Commits, in order:

| Time | Commit | Message |
|---|---|---|
| 12:01 | `338217e` | start |
| 12:12 | `7a59784` | P0: foundation, gate green |
| 12:32 | `2f071ea` | P1: tenancy and catalogue, gate green |
| 12:38 | `80d2bfc` | review: fix P0 findings |
| 13:00 | `862a08f` | P2: orders core, gate green |
| 13:41 | `40c337c` | PA: teams (Addendum A), gate green |
| 14:14 | `435b818` | P3: money and queue, gate green |
| 14:27 | `aa60f80` | P4: webhooks, attendees and covers; gate pending P3 integration |
| 14:38 | `c083df4` | Merge origin/master into p4-edge; P3/P4 integration gate green |
| 14:44 | `c761cb9` | PB1: fees and tax, gate green |
| 15:00 | `2179098` | PB2: promo codes, gate green |
| 15:15 | `da41928` | PB3: transfers, gate green |
| 15:40 | `7a14e40` | PB4: reserved seats, gate green |
| 15:40 | `d7c185c` | PB4: log reserved seats gate |
| 15:41 | `ec19844` | docs: use measured PB4 gate timing |
| 15:52 | `ef79ba6` | merge: P4 + Addendum B merge items, gate green |
| 15:53 | `e0409bf` | merge: log P4 + Addendum B gate |

17 commits in total. The spec window ran 10:45 to 19:00 and the first commit is 12:01.

## Gate table

"Gate time" is the time in the harness log; commit times are above. Counts are `passed` and `skipped` from each log entry. The two branches' counts are not comparable until the merge: PB1 to PB4 ran on `master` without P4, and the P4 row ran on `p4-edge` without Addendum B.

| Phase | Gate time | Tests | Reconcile | Notes |
|---|---|---|---|---|
| P0 Foundation | 12:12 | 24 of 24 | not recorded (before `reconcile.sql` was in use) | Healthy in 7 s from a clean start; no secrets in logs |
| P1 Tenancy and catalogue | 12:31 | 53 passed, 2 skipped | not recorded | Healthy in 2 s; first-run pass; no app bugs found by tests |
| P2 Orders core | 12:59 | 93 passed, 2 skipped | 0 rows | 200 buyers on quantity 50 sold exactly 50 |
| PA Teams (Addendum A) | 13:40 | 118 passed, 2 skipped | 0 rows | 25 new tests; healthy in 6 s |
| P3 Money and queue | 14:14 | 153 passed, 2 skipped | 0 rows | 35 new tests in one test-writer run; 1 app bug found by tests |
| P4 Edge (branch, integrated) | 14:38 | 206 passed, 3 skipped, 277.27 s (3 Docker tests: 50.42 s, passed) | 0 rows | Branch gate was "pending P3 integration" at 14:27 |
| PB1 Fees and tax | 14:43 | 162 passed, 2 skipped | 0 rows | 9 new tests; 4 new reconcile checks |
| PB2 Promo codes | 15:00 | 176 passed, 2 skipped | 0 rows | 14 new tests; 2 app bugs found by tests |
| PB3 Transfers | 15:15 | 187 passed, 2 skipped | 0 rows | 11 new tests |
| PB4 Reserved seats | 15:40 | 223 passed, 2 skipped, 130.27 s | 0 rows | Built by Codex; 36 new cases |
| P4 + Addendum B merge | 15:51 | **285 passed, 3 skipped, 225.80 s** | 0 rows | 9 new regressions; 25 log lines, no errors or secrets |
| P5 Hardening | 17:06 | 302 passed, 1 mode-specific skip, 366.81 s; complementary disabled-docs case passed separately | 0 rows on both DBs | 6,956 fuzz cases / 0 server errors; 25,240 load requests / 0 errors; worst route p95 327.86 ms; both scans 0 findings |
| Fable review fixes | 17:38 | 347 passed, 1 mode-specific skip, 392.28 s, Docker tests enabled | 0 rows | 6 findings fixed; 13 new test functions (45 cases); 14 log lines, no errors or secrets |
| Contract audit fixes | 18:16 | 351 passed, 1 mode-specific skip, 397.68 s, Docker tests enabled | 0 rows | 4 audit fixes; 4 new regression tests; 10 existing test files and `conftest.py` updated to the new contract; 14 log lines, no errors or secrets |
| P6 Ship | separate gate | Outside this measurement task | Outside this measurement task | P5 results do not assert a P6 ship gate |

## How each addendum was handled

| Addendum | Arrived | Plan file | Slices | Minutes | Tests added |
|---|---|---|---|---|---|
| A: Teams | 12:58, during the P2 gate run | `docs/plans/PA.md`; approved by the human with no changes (plan 13:00 to 13:15, build 13:20 to 13:35) | One phase, PA | 42 (arrival to gate at 13:40) | 25 (13 contract, 6 visibility and security including the R5 and R6 team matrices, 3 concurrency, 3 pagination) |
| B: Promo codes, transfers, seats, fees | During P3; exact time not recorded | `docs/plans/PB.md`; approved with 2 changes (14:00 to 14:26 plan) | Four: PB1 fees and tax (gate 14:43), PB2 promo codes (15:00), PB3 transfers (15:15), PB4 reserved seats (15:40, Codex), then the P4 merge items (15:52) | From plan start (14:00): 100 minutes to the last slice gate, 112 to the merge gate. Arrival-to-gate duration is unavailable because the arrival timestamp was not recorded. | 70 (FT1 to FT9, PC1 to PC9, TR1 to TR8, ST1 to ST9 with their matrices), plus 9 merge regressions |

For both, the procedure was: finish the current gate first, save the addendum as `docs/addenda/<letter>.md`, write the plan, log plan-versus-spec conflicts in `DECISIONS.md` (P-5 to P-7 for A, P-9 and P-10 for B), add matrix rows and a contract section to `docs/PLAN.md` (section 11 for A, section 12 for B), then build, gate and commit. B was sliced so a finished slice stayed safe if time ran out (P-9). The workflow is written down in the `addendum-intake` skill.

## Bugs caught before submission

Source: the log's bug table and the phase entries. "Tests" are the blind suite.

| When | Caught by | Bug | Fix |
|---|---|---|---|
| P0, 12:37 | Codex | Login rate limit bypassable: 30 parallel wrong logins all got 401 | Advisory lock per email; `test_login_rate_limit_concurrent` |
| P0, 12:37 | Codex | Validation errors echoed unknown JSON key names | Declared-field allowlist; `test_validation_does_not_echo_field_names` |
| P0, 12:37 | Codex | Fabricated cursors accepted | HMAC-signed cursors; `test_fabricated_cursor_rejected` |
| P0, 12:37 | Codex | `limit=0000000` clamped to 100 instead of 400 | Strip leading zeros; `test_limit_zero_padded` |
| P0, 12:37 | Codex | Trailing slash returned 307 with no error envelope | `redirect_slashes=False`; `test_trailing_slash_no_redirect` |
| P0, 12:37 | Codex | Hardcoded default DB password in compose | `init` service generates secrets; `test_no_hardcoded_db_credentials` |
| P0, 12:12 | Tests (a bug in a test) | `test_me` sent `Authorization: Bearer ` with a trailing space, which httpx refuses to send, so the case could never run | Removed that one case; no app change |
| P3, 14:10 | Tests (TA25) | Event create and PATCH semantic 400s ran after the team permission check, so staff got 403 instead of 400 (decision 86) | Resolve times and merge the PATCH before the team lookup; `test_event_body_400_before_team_403` |
| PB1, 14:40 | `reconcile.sql` (a bug in the script) | New pricing check compared a row to a 2-column subquery, a SQL error that failed every concurrency test's reconcile | Rewrote with `CROSS JOIN LATERAL`; no app change |
| PB2, 15:00 | Tests (PC2) | Promo code `"ABCD\n"` passed the `^...$` regex (Python's `$` matches before a final newline) and hit the DB CHECK: a 500 | `\A...\Z` on the promo regex and on every other regex in the app (decision 104) |
| PB2, 15:00 | Tests (PC3) | Promo PATCH `{}` on a cancelled event returned 200 instead of 409 `event_cancelled` | The no-op path goes through the service, which checks the event |
| P4 | Security review (reviewer not named in the log) | Per-operation HTTPX timeout let slow headers exceed the required 5 s | One absolute deadline over DNS, connect, TLS and headers |
| P4 | Not recorded | Allowlist matching: trailing dots could exempt another hostname | Case-fold only |
| P4 | Not recorded | Plain staff got the wrong code on webhook DELETE and deliveries for an existing in-org webhook | Existing in-org resource gives 403; other leads' webhooks stay 404 |
| PB4 | Codex review | Non-ASCII case normalization aliased seat labels | ASCII validation before upper-casing, with a regression case |
| P4 + B merge | Codex review | HTTPX INFO request logs contained full callback URLs, exposing query credentials | Suppressed HTTPX informational logging; `test_webhook_query_token_absent_from_logs` |

Totals from the table: 14 app or config bugs (8 by Codex, 3 by the blind tests, 1 by a security review, 2 with no recorded finder), plus 1 bug in `reconcile.sql` and 1 bug in a test. Test-writer and builder phases P1, P2, PA and PB3 record "tests passed on first run".

Other P4 log lines record test-environment issues, not app bugs: two P4 tests were blocked until P3's check-in route existed, and one used a pre-correction fixture.

## Cross-model review findings and fixes

`harness/review-findings.md` holds six findings from the Codex review of P0 at commit `7a59784`, all fixed (table below). Its working-tree copy also carries a second, final Codex review of `master` at `e0409bf`, written after the gate table above and not part of the docs commit that added this file (see [the final review](#final-review-of-e0409bf-astra)). A third, by Fable, follows it ([Fable review](#fable-review-after-e0409bf)).

The P0 findings:

| Severity | File | Problem | Status |
|---|---|---|---|
| medium | `app/auth/service.py` | Concurrent logins all see fewer than 10 failures and keep guessing | fixed by claude |
| medium | `app/core/validation.py` | Unknown field names echoed in messages | fixed by claude |
| medium | `app/core/pagination.py` | Fabricated cursors accepted | fixed by claude |
| low | `app/core/pagination.py` | `parse_limit("0000000")` returned 100 | fixed by claude |
| medium | `app/main.py` | Slash redirects bypass the error envelope | fixed by claude |
| medium | `docker-compose.yml` | Committed default DB credential | fixed by claude |

That is 5 medium and 1 low, none critical or high, so no `review:`-prefixed regression test was needed under the `AGENTS.md` rule beyond the six tests added with the fix commit (`80d2bfc`, "review: fix P0 findings", 12:38, six minutes after the P1 commit). Later review results (P4 deadline and allowlist, PB4 label aliasing, HTTPX log leak) were logged in `harness-log.md` only.

### Final review of `e0409bf` (Astra)

This is the historical review state. All eleven findings below were subsequently
resolved by `45cb906` (documentation) and `8e146ae` (the ten remaining fixes).

Recorded in the working-tree copy of `harness/review-findings.md` at the time of writing: **0 critical, 0 high, 6 medium, 5 low, all open.** Its verification notes record a clean-volume rebuild healthy, and a full run with Docker tests enabled of **287 passed and 1 failed in 272.99 s**; the failure is a test-isolation problem (the env-override test leaves the app with an empty webhook allowlist, so a later webhook test fails at registration) and passed when run separately. Its own top five, in repair order:

1. Recheck `max_per_order` from the locked ticket-type rows in `app/orders/service.py` (medium): a concurrent catalog edit can mix the old limit with the new price.
2. Widen the multiplications in `scripts/reconcile.sql` (medium): an order of 22 units at 100,000,000 cents overflows `integer` and disables the audit.
3. Supply the root README and harness report (medium): resolved by the docs commit that added this file.
4. Keep valid CSV rows when a sibling field exceeds Python's default CSV field limit (medium).
5. Resolve a body-referenced event team before timezone or date errors (medium; conflicts with decision 86).

The other open findings are low or medium input-cap mismatches on promo codes, amount and redemption limits, a 101-ticket-type promo list, and a four-digit year format. Nothing in this docs commit fixes them (the task forbade touching `app/`, `tests/` and the scripts); see the file for the full list.

### Fable review after `e0409bf`

A read-only review of transfers, promos, seats and webhooks recorded **6 findings (1 medium, 5 low)**, all fixed by Opus in Cursor with a regression test each (`tests/security/test_review_fable.py`, `tests/concurrency/test_webhook_delivery_isolation.py`; decisions 141 to 146), Run against the old container first, 31 of the 45 new cases failed; the other 14 cover behavior that was already correct (for example wrong-type quantities):

| Severity | Problem | Fix |
|---|---|---|
| medium | Delivery shared one thread with the expiry sweeper; a hanging endpoint delayed every org's deliveries (10.5 s observed) and order expiry | 3 delivery threads per process, separate from the sweeper, at most one delivery in flight per webhook |
| low | Registration DNS had no deadline and held a DB connection | 2 s deadline on a bounded resolver pool; connection released before resolving |
| low | Unresolvable hosts and metadata names accepted at registration | 400 unless allowlisted (decision 19 in PLAN section 5 amended) |
| low | Registration and delivery parsed URLs differently | One parser; whitespace, control characters and bad ports are 400; IDNA host sent |
| low | Transfer revealed whether the recipient has an account | `holder_name` cleared on transfer |
| low | Quantities above 1,000,000 or seat lists above 1,000 returned `validation_error` | `max_per_order_exceeded` at any size; `validation_error` only for wrong types |

Across both final rounds: **11 Astra findings and 6 Fable findings, 17 of 17 fixed.**

Limits of the cross-model review as run:

- It was cross-model for P0 to P3 and the PB slices built by Claude (reviewer and builder were different models).
- It was **not** cross-model for P4 and PB4: Codex built those phases, and the reviews the log attributes to Codex there (the PB4 label aliasing and the HTTPX log leak at the merge) were by the same model.
- The Claude `security-reviewer` subagent had no recorded run during the original build; the human skipped it after PB4 to avoid a duplicate review. P5 later added a bounded read-only `security-reviewer` pass, recorded above, without claiming cross-model review of P4/PB4.

## Human overrides

From the log's override table, plus plan approvals:

| Time | AI proposed | Human decided | Why |
|---|---|---|---|
| 11:41 | Paginate on `(created_at, id)` | Paginate on `seq bigserial` | Rows in one transaction share `now()`, so order inside a batch would be random (DECISIONS P-1) |
| 11:41 | Rate limit at the 12th attempt | Block the 11th attempt | Closer to the literal spec wording (DECISIONS P-2) |
| 17:45 | Keep the 11:41 rule (block once 10 failures are recorded) | Literal reading: block only when more than 10 are recorded; the 12th attempt is the first 429 | Final contract audit (`harness/contract-audit.md`); DECISIONS P-2, 148 |
| 14:20 | PB plan: `GET /me/orders` returns orders without tickets | `/me/orders` items also carry tickets, with `code` omitted on tickets someone else holds (TR6) | Addendum B says `/me/orders` still shows the buyer every ticket of their order, without the code |
| 14:20 | PB plan: security-reviewer subagent after PB4 | Skipped; Codex does the security review | Avoid a duplicate review |
| 14:30 | Leave `app/webhooks` untouched; `emit("ticket.transferred")` would raise | Add one line to `outbox.EVENT_TYPES` | Transfers fire their webhook from PB3 on; trivial merge item |
| 15:15 | Claude builds PB4 after PB3 | Stop after PB3; Codex builds PB4 from `docs/plans/PB.md` | Human's call on splitting the work |
| after the 13:00 to 13:15 plan | Plan PA (`docs/plans/PA.md`) | Approved with no changes | |

One case went the other way: the P3 instruction listed `invalid_order_state` before the "ticket of another order" 400, and the builder kept the spec's global priority (400 before 409) instead, logged as DECISIONS 88.

## Token and budget management

Token counts and spend per agent, per phase or in total are **unavailable**: the repo records no usage figures, and endpoint benchmarks cannot reconstruct historical billing. What the repo does show about managing effort and context:

- **Plan files as hand-off.** `docs/plans/PA.md` and `PB.md` carry context between sessions and between builders; Codex built PB4 from `PB.md`.
- **Append-only logs as memory.** `harness/harness-log.md` and `DECISIONS.md` hold results and judgment calls outside any chat context.
- **Slicing to protect time.** Addendum B was cut into four slices, each with its own migration, tests, gate and commit (DECISIONS P-9).
- **Parallel builders.** P4 ran on `p4-edge` while P2 to P3 ran on `master`.
- **Skipping a duplicate review.** The human skipped the security-reviewer subagent after PB4 because Codex was already reviewing.
- **Rules instead of repetition.** `CLAUDE.md` holds the 13 non-negotiables once, instead of restating them in each prompt; the test-writer and reviewer definitions carry their own rules.
- **One test-writer run per phase** where the log records it (P3: 35 tests in one run).
- **Wall-clock budget.** The log's plan-versus-actual times (for example Addendum A in 42 minutes) are the only budget record.

## Lessons learned

Each lesson is tied to evidence in the log or the code.

1. **Review found what the tests missed early.** The P0 gate had 24 passing tests, and Codex still found six issues the same hour. After P0, blind tests found the remaining spec-priority and regex bugs (TA25, PC2, PC3), and several phases record a first-run pass.
2. **Where the plan and the spec disagree, write it down at once.** Ten plan conflicts (P-1 to P-10) were logged. The plan was wrong or silent on pagination order, the rate limit threshold, the `emit` signature, one reconcile claim (P-8) and the lock order for promo codes and seats.
3. **A cross-cutting bug wants a cross-cutting fix.** The `$` versus `\Z` regex bug (PC2) was fixed everywhere in one pass because validation lives in a few modules.
4. **Single writers made the addenda cheap.** Counters and seats only in `inventory/service.py`, the ledger only through `ledger.append`, webhooks only through `emit()`, shapes only in `serializers.py`. PB3 needed one line under `app/webhooks`; seats stayed inside inventory.
5. **A second builder costs a merge.** P4's branch gate was "pending P3 integration" for 11 minutes (14:27 to 14:38), two tests were blocked until the P3 routes existed, and the final merge added four plan merge items and nine regressions (15:40 to 15:52).
6. **Same-model review is weaker.** For P4 and PB4 the builder and reviewer were both Codex, and the Claude security-reviewer was skipped. The review still caught two real bugs, but it was not independent.
7. **P4 and PB4 tests were not blind.** The log records a test-writer run for P3 but not for P4 or PB4; their tests came with the Codex-built code.
8. **Own the oracle's bugs too.** `reconcile.sql` had its own SQL bug (14:40). A checker needs a run on clean data before it is trusted.
9. **The addenda used the original hardening slot.** PLAN scheduled P5 for 15:35 to 16:35. At `e0409bf` the P5 and P6 rows were still empty. The later P5 run completed 25,240 load requests (worst p95 327.86 ms), 6,956 fuzz cases with zero server errors, and both scans with zero findings.
10. **Skills written afterwards only describe.** The three skills were written after the work. They are a checklist for the next build, not evidence that they improved this one.

## How to reuse this harness

1. Copy `CLAUDE.md` and `AGENTS.md`, replace the product-specific rules (pipeline, lock order, single writers) with your own, and keep the structure: role, commands, non-negotiables, workflow, what to log.
2. Copy `.claude/agents/` (`test-writer`, `security-reviewer`) and `.claude/skills/` (`phase-gate`, `addendum-intake`, `cross-model-review`). Keep the test-writer blind: allow it to read the spec and the traceability matrix, never the code.
3. Write `docs/PLAN.md` with a traceability matrix before building: one row per spec rule, the test name, and the phase when it must be green.
4. Make an independent invariant oracle (here `scripts/reconcile.sql`) and run it after every concurrency test.
5. Use two builders on separate branches only when the code is separable, freeze the shared contracts first, and budget a merge slot with a named list of merge items.
6. For every phase: clean-container gate, commit `Pn: title, gate green`, push, then log the gate, bugs and overrides (the `phase-gate` skill).
7. For every addendum: finish the current gate, save it, write and approve a plan file, slice it, log conflicts in `DECISIONS.md` (the `addendum-intake` skill).
8. For every review: findings file with severity, fix critical and high with a regression test, record who caught what (the `cross-model-review` skill).
9. Start logging token and cost per phase from the first commit. This build did not, and so cannot report it.
