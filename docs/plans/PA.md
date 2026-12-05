# Phase PA: Addendum A (Teams), before P3

## Context
Addendum A (`docs/addenda/A.md`, arrived 12:58, during the P2 gate) adds nested teams to orgs. Staff who belong to teams can only see events their teams cover, leads get refunds, ledger and webhooks for the events they lead, and lead webhooks are filtered when an event fires. P2 is green and committed. Doing PA before P3 means the refund, ledger, check-in, attendee, CSV, cover and webhook routes get built against the visibility helper from the start, not patched in later. The spec wins over PLAN.md, and every judgment call goes into DECISIONS.md.

## 1. Migration `migrations/002_teams.sql`
```sql
teams(id uuid PK, seq bigserial UNIQUE, org_id FK organizations, parent_team_id uuid NULL,
      name text, depth smallint CHECK (depth BETWEEN 1 AND 5), created_at,
      UNIQUE (id, org_id),
      FOREIGN KEY (parent_team_id, org_id) REFERENCES teams(id, org_id),   -- parent in same org
      CHECK ((parent_team_id IS NULL) = (depth = 1)), CHECK (parent_team_id <> id))
  idx (org_id, seq), (parent_team_id)
team_memberships(team_id, org_id, user_id, seq bigserial UNIQUE, role CHECK IN ('lead','member'),
      created_at, PK (team_id, user_id),
      FK (team_id, org_id) -> teams(id, org_id) ON DELETE CASCADE,           -- deleting a team drops memberships
      FK (org_id, user_id) -> memberships(org_id, user_id) ON DELETE CASCADE) -- rule 1 + org removal drops teams
  idx (team_id, seq), (org_id, user_id)
ALTER events   ADD team_id uuid NULL, FK (team_id, org_id) -> teams(id, org_id)  -- also backs up team_not_empty
  idx (team_id) WHERE team_id IS NOT NULL
ALTER webhooks ADD lead_user_id uuid NULL REFERENCES users(id)   -- NULL = org-wide (owner-created)
```
The DB enforces these on its own: depth 1..5, same-org parents, events and memberships, membership requires org membership, and a team with events cannot be deleted.

**The one subtree definition, and the predicates, as SQL functions in the same migration** (so no query is ever built by string concatenation):
```sql
team_subtree(p_roots uuid[]) RETURNS SETOF uuid  STABLE
  -- WITH RECURSIVE sub(id,n): roots, then children joined on parent_team_id, guard n < 5; SELECT DISTINCT id
event_covered(p_team uuid, p_all bool, p_teams uuid[]) RETURNS bool IMMUTABLE  -- p_all OR p_team IS NULL OR p_team = ANY(p_teams)
event_led(p_team uuid, p_all bool, p_teams uuid[])     RETURNS bool IMMUTABLE  -- p_all OR coalesce(p_team = ANY(p_teams), false)
```
`event_covered` and `event_led` are single-expression SQL functions, so Postgres inlines them and they cost nothing per row.

## 2. The central helper: `app/core/visibility.py` (new)
```python
@dataclass(frozen=True)
class Access:            # one per request, per org
    org_id; user_id; role
    covers_all: bool     # owner, or staff in no team (rules 2, 3)
    covered: tuple[str]  # team_subtree(all my teams)          (rule 4)
    leads_all: bool      # owner only
    led: tuple[str]      # team_subtree(teams where I am lead) (rule 5)
    is_owner / is_lead (led non-empty)
    params() -> {"vis_all","vis_teams","lead_all","lead_teams"}   # bind params for the SQL predicates
    require(action)        # existing role-level PERMISSIONS -> 403
    require_lead_scope()   # owner or is_lead, else 403 (ledger, webhooks)
    require_leads(row)     # owner or row["led"], else 403 (refunds, event team moves)

load_access(ctx) -> (org, Access)       # wraps authz.load_org_member (404); for staff, ONE query:
    # SELECT EXISTS(my memberships) AS in_team,
    #        ARRAY(SELECT team_subtree(ARRAY(my team ids)))  AS covered,
    #        ARRAY(SELECT team_subtree(ARRAY(my lead team ids))) AS led
access_for(db, org_id, user_id, role)   # same thing for routes without org in the path (/orders/{id})
load_event(ctx, access, path="event_id")  # org-scoped AND event_covered(...) in WHERE; adds team_id and
                                          # event_led(...) AS led. Missing or not covered -> 404
load_org_order(ctx, access, path="order_id")  # orders JOIN events, same predicate -> 404 (P3 refunds)
covers_event(db, access, event_id) -> bool
```
Owners skip the scope query, so owner requests (what the perf test measures) add no extra round trip.
`events.service.load_event` is renamed to `reload_event`, and its docstring says it is only called after `visibility.load_event` has authorized the caller.

Lists use the predicate in SQL with `**access.params()`:
- `GET /orgs/{o}/events`: `AND event_covered(e.team_id, :vis_all, CAST(:vis_teams AS uuid[]))`
- `GET /orgs/{o}/orders`: `orders o JOIN events e ON e.id = o.event_id ... AND event_covered(...)`
- P3 ledger, page and `summary`: `ledger_entries l JOIN orders o JOIN events e ... AND event_led(e.team_id, :lead_all, :lead_teams)`
- P4 attendees, CSV, check-in, covers: scoped to the event, so they are filtered by the `load_event` 404.

## 3. Error priority (what the helper guarantees)
Handler order stays: auth 401 > `load_access` (org 404) > `load_event` / `load_org_order` (404 if missing **or not covered**) > `access.require*` 403 > body 400 > body-referenced ids (`team_id`, `parent_team_id`, `user_id`: malformed or unknown is 404) > fine-grained 403 > semantic 400 > 409.
So staff who cannot see an event get 404 even on owner-only actions such as cancel. Staff who can see it but lack the right get 403.
`/orders/{id}`: the buyer is unaffected (rule 9). A non-buyer member gets 404 if `covers_event` is false; if it is true, GET returns 200 and pay or cancel returns 403.

## 4. Team endpoints: `app/teams/{routes,service,schemas}.py` (new, registered in `main.py`)
| Route | Checks, in order |
|---|---|
| POST /teams | org 404 > not owner and leads no team: 403 > body 400 > parent 404 > root needs owner, child needs `parent ∈ access.led` (else 403) > parent.depth + 1 > 5: `team_too_deep` > insert depth = parent.depth + 1 |
| GET /teams, GET /teams/{t}/members | any member; team 404; paginated on seq |
| PATCH /teams/{t} | team 404 > owner 403 > body 400 (`{}` is 400, `parent_team_id: null` moves the team to root) > parent 404 > `team_cycle` if the new parent is in `team_subtree([t])` > `team_too_deep` if new_depth + (max subtree depth − old depth) > 5 > one UPDATE that shifts the depth of the whole subtree and sets the parent |
| DELETE /teams/{t} | team 404 > owner 403 > child teams or any event: 409 `team_not_empty` > delete (memberships cascade) |
| POST /teams/{t}/members | team 404 > not owner and t ∉ led: 403 > body 400 > target not an org member: 404 > lead only: target must already be in a team ∈ led (this also covers "first team"), else 403 > role ∉ {lead, member}: 400 > `already_member` 409 |
| DELETE /teams/{t}/members/{u} | team 404 > u not in t: 404 > owner, or t ∈ led and u has more than one team in the org (last team is owner-only, self included), else 403 > delete |

**Lock order for tree and membership changes.** Every team create, PATCH or DELETE and every team-membership add or remove takes `organizations FOR NO KEY UPDATE` first. Under that lock it re-reads the team rows, recomputes `Access` (as the existing `_require_still_owner` does for members), and only then checks cycle, depth and emptiness. All tree changes in an org are therefore serialized, so two concurrent moves cannot form a cycle or push a team past depth 5. Event create or PATCH that sets `team_id` takes the org row `FOR SHARE`, then re-reads the team and re-checks coverage. That serializes it against team delete, so we never hit an FK 500, and against concurrent membership changes. Org member removal (T11, already under the org lock) drops team memberships through the cascade. New lock order: idempotency key > **org (tree, membership and team-ref writes)** > event > orders > tickets > ticket types > waitlist > inserts.

## 5. Events and team_id (`app/events/*`)
- Schema: `team_id: str | None` on create and PATCH. The serializer adds `team_id` to every event object, public ones included.
- Create: staff in teams may pass null or a team in `access.covered`. Owners and staff in no team may pass any team in the org. Otherwise 403.
- PATCH `team_id` (only when it differs from the current value): allowed for the owner, or when `require_leads(event)` passes **and** the new team is in `access.led`. A lead cannot move an event to null. Anyone else who can see the event gets 403. Locks: org SHARE, then event exclusive.
- Every org event route switches to `visibility.load_access` + `visibility.load_event`.

## 6. Webhooks and emit (`app/webhooks/outbox.py`)
`emit(db, org_id, type, data, *, event_id)`: `event_id` becomes a **required** keyword (a change to a frozen contract, logged as P-5). Both current calls in `orders/service.py` are updated. The INSERT adds:
`AND (w.lead_user_id IS NULL OR EXISTS (SELECT 1 FROM events e WHERE e.id = :ev AND e.team_id IN (SELECT team_subtree(ARRAY(SELECT team_id FROM team_memberships WHERE org_id = w.org_id AND user_id = w.lead_user_id AND role = 'lead')))))`
It is evaluated inside the business transaction, so it uses the memberships and the event's team as they are when the event fires. A removed lead's webhooks match nothing.

## 7. How P3 and P4 must use the helper (added to PLAN.md §11 and to CLAUDE.md as non-negotiable 13)
- Every `/orgs/{orgId}/...` handler that touches events, orders, tickets, the ledger or webhooks starts with `org, access = visibility.load_access(ctx)`. Calling `authz.load_org_member` directly is reserved for org, member and team routes.
- An event in the path goes through `visibility.load_event`. An order in the org path (refunds) goes through `visibility.load_org_order`. Never use a bare `WHERE id = :id AND org_id = :org` for these.
- Refunds: `access.require_leads(order_row)`. Ledger: `access.require_lead_scope()`, then the `event_led(...)` predicate on both the page and the summary.
- Webhooks: `require_lead_scope()`. On create, `lead_user_id = None if access.is_owner else user`. List, delete and deliveries filter on `(:is_owner OR w.lead_user_id = :uid)`, and another user's webhook is 404.
- Check-in, attendees, CSV and covers: `load_event` via the helper, then `access.require("checkin"|"attendees"|"covers.upload")`. Cancel: `load_event`, then `require("events.cancel")`.
- Every `emit(...)` passes `event_id=`.

## 8. Other files
- `app/core/errors.py`: `team_too_deep`, `team_cycle` (400), `team_not_empty` (409).
- `app/core/authz.py`: PERMISSIONS gains `teams.view` (both roles) and `teams.admin` (owner).
- `app/serializers.py` (append only): `team` → `{id, org_id, name, parent_team_id, created_at}`, `team_member` → `{user, role}`, `team_membership` → `{team_id, user, role}`, plus `team_id` on `event`.
- `app/orders/routes.py`: the member path uses `access_for` and `covers_event`. The org order list uses the join and predicate.
- `scripts/reconcile.sql`: two new zero-row checks: child.depth = parent.depth + 1, and no team deeper than 5.
- `docs/PLAN.md`: §8 traceability rows below and §11 "Addendum A contract" (section 7 above). `CLAUDE.md`: non-negotiable 13 and the lock-order line.

## 9. New traceability rows (PLAN.md §8)
| # | Rule | Test | Phase |
|---|---|---|---|
| TA1 | Root team owner-only (staff and lead 403); 201 `{team}` shape | `test_team_create_root_owner_only` | PA |
| TA2 | Lead of the parent or an ancestor creates a child; others 403; other-org parent 404 | `test_team_create_child_lead` | PA |
| TA3 | Team list and team member list for any member, paginated; outsider 404 | `test_team_lists` | PA |
| TA4 | PATCH and DELETE owner-only (lead 403); rename and reparent | `test_team_patch_delete_owner_only` | PA |
| TA5 | Depth 5: creating or moving so that any team is at level 6 gives 400 `team_too_deep` | `test_team_depth_limit` | PA |
| TA6 | Parent is self or a descendant: 400 `team_cycle` | `test_team_cycle` | PA |
| TA7 | Delete with children or events: 409 `team_not_empty`; delete drops memberships | `test_team_delete_rules` | PA |
| TA8 | Join requires org membership (404); add 201 `{team_id, user, role}`; duplicate 409 `already_member` whatever the role; remove of a non-member 404 | `test_team_member_add_remove` | PA |
| TA9 | Lead manages only its subtree, only users already in it; first and last team owner-only (403, self included) | `test_team_lead_member_limits` | PA |
| TA10 | Org removal drops all teams; leaving the last team restores full access | `test_team_membership_lifecycle` | PA |
| TA11 | Visibility: no-team staff see all; team staff see no-team events plus their subtree; nothing upward or sideways | `test_team_visibility_tree` | PA |
| TA12 | Invisible event is 404 on every event-scoped route and its orders; visible but forbidden is 403 | `test_team_invisible_404_matrix` | PA (extended at P3/P4) |
| TA13 | Org event list and org order list are filtered | `test_team_lists_filtered` | PA (attendees, CSV, ledger at P3/P4) |
| TA14 | `team_id` on create, update and every event object (public too); other-org or unknown team 404 | `test_event_team_id_field` | PA |
| TA15 | On create, team staff may only use covered teams or null (403); no-team staff may use any | `test_event_team_create_perms` | PA |
| TA16 | Changing `team_id`: owner, or lead of the current and the new team; lead to null 403; others 403 | `test_event_team_move_perms` | PA |
| TA17 | Owners unaffected even when in teams; public and buyer routes unaffected | `test_team_owner_public_unaffected` | PA |
| TA18 | Concurrent reparenting never yields a cycle or depth over 5 (exactly one of A↔B wins) | `test_team_tree_race` | PA |
| TA19 | Lead refunds only for led events; covered but not led 403 | `test_lead_refunds` | P3 |
| TA20 | Lead ledger has only led entries, and the summary matches; non-lead staff 403 | `test_lead_ledger` | P3 |
| TA21 | Lead webhook CRUD is own-only (others 404); owner sees all | `test_lead_webhooks_crud` | P4 |
| TA22 | Lead webhook gets only events it leads at fire time; nothing after removal | `test_lead_webhook_filtering` | P4 |
R5, R6 and R9 are extended to the 7 team routes.

## 10. DECISIONS.md entries (spec gaps)
P-5 the `emit` signature gains a required `event_id` (frozen contract amended). P-6 the lock order gains the org lock for tree, membership and team-reference writes. Then:
A1 the shapes in section 8. A2 team names are 1-200 characters after trimming and need not be unique. A3 PATCH `{}` is 400 ("either, or both"), `parent_team_id: null` makes the team a root, `name: null` is 400. A4 the body is shape-validated (400) before body-referenced ids are looked up; a malformed or unknown id is 404, a non-string is 400 (same as decision 21). A5 team create and member add use the check order in the table above. A6 cycle is checked before depth, and moving to the current parent is a no-op. A7 `team_not_empty` counts events in any status. A8 "that subtree" means the union of the subtrees the lead leads. A9 removal: 404 (not in team) comes before 403. A10 "lead" means holding the lead role in at least one team now; former leads get 403 on ledger and webhooks; a lead with no events gets an empty ledger with a zero summary. A11 owner-created webhooks stay org-wide even if the owner is later demoted; lead webhooks stay lead-scoped; owners list and delete every webhook. A12 the lead filter is evaluated at emit time. A13 PATCH with the current `team_id` is a no-op and needs no move right. A14 a demoted owner who belongs to teams becomes restricted immediately. A15 team lists are not filtered by visibility. A16 visibility is computed per request and recomputed under the org lock for team-related writes. A17 public event objects include `team_id`. A18 the order and route rules in section 3. A19 events with no team are led by nobody, so refunds on them are owner-only. A20 a team role can't be changed in place: remove the member and add them again. A21 depth is stored, with a DB CHECK as backstop.

## 11. Build sequence and verification
1. Migration, errors, serializers, `visibility.py`, then `teams/*`, then events, orders and outbox changes. Update PLAN.md, CLAUDE.md, DECISIONS.md and reconcile.sql.
2. **test-writer, once**, for TA1-TA18 plus the R5/R6/R9 extensions (black-box, spec + addendum + PLAN §8 + DECISIONS only), in `tests/contract/test_teams.py`, `tests/security/test_team_visibility.py` and `tests/concurrency/test_teams_concurrency.py`.
3. Gate against a fresh container: `docker compose down -v && docker compose up -d --build`, `curl -s localhost:8080/api/health`, `BASE_URL=http://localhost:8080 pytest tests -q -x` (the full suite, not just PA), `reconcile.sql` returns 0 rows, and `docker compose logs app` has no secrets or 500s. If a test fails, fix the app. A test is changed only if it contradicts the spec, and that change is logged.
4. Commit `PA: teams, gate green` (with `docs/addenda/A.md`), push, then append to `harness/harness-log.md`: the gate row, the addendum row (arrived 12:58, implemented time, minutes, tests added), and any bugs the tests caught.
