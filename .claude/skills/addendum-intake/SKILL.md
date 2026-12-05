---
name: addendum-intake
description: Take in a new spec addendum for Gatehouse. Use when the organizers release an addendum partway through the build. Covers saving it, finishing the current gate, writing and approving a plan file, logging plan conflicts, adding matrix rows, slicing the work, and recording arrival time, minutes and tests added.
---

# Addendum intake

> Written at the end of the build to codify the workflow used for Addendum A (teams) and Addendum B (promo codes, transfers, seats, fees fixes). It was not available during the build.

Addenda are part of the scored spec. They override the original spec only where they say so. Where `docs/PLAN.md` and the spec disagree, the spec wins and the conflict goes in `DECISIONS.md`.

## 1. Note the arrival time

Write down when it arrived and what phase was running. Addendum A arrived at 12:58, during the P2 gate run. Addendum B arrived during P3 (exact time not recorded, which made its "minutes from arrival" unmeasurable). Record the exact time in `harness/harness-log.md` this time.

## 2. Save it and finish the current gate

- Save the text unchanged as `docs/addenda/<letter>.md` (`A.md`, `B.md`). CLAUDE.md says `NN.md`; the files actually used letters.
- Finish the current phase to its gate first, unless the addendum changes the runtime contract (CLAUDE.md workflow).
- Never edit `docs/SPEC.md` or `docs/addenda/`.

## 3. Read it against the code and the plan

- List what it changes in the runtime contract: new routes, new fields on existing shapes, new error codes, new webhook types, new permission rules.
- List every place it collides with the plan or with an earlier decision (for Addendum A: `emit` needed an `event_id`; for Addendum B: lock order for promo rows and seats).
- List the seams in `docs/PLAN.md` section 9 that absorb it (one line in `PERMISSIONS`, one `emit()` call, `NNN_*.sql` plus one serializer, `inventory/service.py` only, an `errors.py` entry).

## 4. Write the plan file and get approval

Create `docs/plans/P<letter>.md` (`PA.md`, `PB.md`). It should contain: context, the migration (tables, columns, CHECKs and unique indexes as DB backstops), the helper or module that will be the single place for the new rule, the lock order change, the single-writer rules, the new error codes, the traceability rows, the slices and what each slice's gate is, and a merge section if another builder works in parallel.

Hand the plan to the human. Record the outcome: Addendum A's plan was approved with no changes; Addendum B's was approved with two changes (`/me/orders` carries tickets with codes hidden, and no security-reviewer pass after PB4).

## 5. Update the contract documents

- `docs/PLAN.md`: add the matrix rows (new ids and test names, with the phase), and a contract section (section 11 for A, section 12 for B). Add the addendum's rules to the traceability matrix.
- `DECISIONS.md`: add each judgment call as a new numbered entry (never renumber), and each plan conflict as `P-n` with plan said, we do, why.
- `CLAUDE.md` or `AGENTS.md`: only if a non-negotiable changes (for example the lock order).

## 6. Slice the work

Cut it into slices that each have their own migration, tests, gate and commit, so a finished slice is safe if time runs out. Addendum B ran as PB1 fees and tax, PB2 promo codes, PB3 transfers, PB4 reserved seats (DECISIONS P-9). If a second builder takes a slice, give them the plan file, freeze the shared contracts, and list merge items up front.

## 7. Build and test

- Tests come from the `test-writer` subagent, blind to `app/`, using the new matrix rows. Existing tests change only where the addendum changes the contract (extended exact key sets, new fields), and each such change is logged.
- Keep `emit()` calls, ledger writes, counter changes and response shapes in their single-writer modules.
- Add the new invariants to `scripts/reconcile.sql` (Addendum B added 4 pricing, 4 promo and 5 seat checks).
- Run the `phase-gate` skill for each slice.

## 8. Record the result

In the harness log's Addenda table: arrival time, plan file, slices with their gate times, minutes (arrival to last gate, or "not measured" if the arrival time was not logged), tests added.

Recorded for reference: Addendum A took 42 minutes (12:58 to 13:40) and added 25 tests; Addendum B ran from a 14:00 to 14:26 plan to a 15:40 last slice gate and the 15:51 merge gate, and added 70 tests plus 9 merge regressions.
