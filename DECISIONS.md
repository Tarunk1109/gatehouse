# Decisions

Judgment calls where the spec is silent or ambiguous, and conflicts between the
plan (`docs/PLAN.md`) and the spec or `CLAUDE.md` amendments. Where they disagree,
the spec wins, then the CLAUDE.md amendments, then the plan.

## Plan conflicts

| # | Plan said | We do | Why |
|---|---|---|---|
| P-1 | Paginate on `(created_at, id)` (PLAN §2) | Every listed table has `seq bigserial`; lists paginate on `(scope, seq)` and the cursor encodes `seq` | Rows inserted in one transaction share `now()`, so `(created_at, id)` orders a batch (one order's tickets, a CSV import) randomly. CLAUDE.md amendment. |
| P-2 | Login 429 from the 12th attempt, "more than 10 recorded failures" (PLAN §4.9, §5.3) | Block when **10 or more** failures for that email are already recorded in the last 60 s, so the **11th** attempt returns 429, even with the right password | The spec says "more than 10 failed logins for one email within 60 seconds returns 429". The human chose the reading closest to that wording: after 10 failures, the next (11th) attempt is refused. It is also the stricter choice against brute force. CLAUDE.md amendment. |

## Runtime and platform (P0)

1. **Stack:** Python 3.12, FastAPI used only as a router (handlers take the raw `Request`), sync SQLAlchemy Core with psycopg 3 and parameterized `text()` SQL, Postgres 16. Four uvicorn workers.
2. **Unknown route and wrong method** both return `404 not_found` with the error envelope.
3. **Unexpected server errors** return `500 {"error": {"code": "internal_error", ...}}`. `internal_error` is the one code not in the spec's table; the spec defines no 5xx code. Only the exception class and route are logged.
4. **Body limits:** JSON bodies over 1 MiB return `413 payload_too_large`. The 413 is raised at the parse step, so it comes after 401, 404 and 403.
5. **Strict input:** unknown body fields are 400; types are strict, with no coercion (`"5"` is not an int, `1.0` is not an int). Strings reject NUL and lone surrogates (400). Empty or non-object JSON bodies are 400. Validation messages name the field and the rule but never echo the input value.
6. **Malformed ids in a path** are 404, not 400.
7. **Secrets** (revised after review): no credential is in the repo. A one-shot compose `init` service writes a random 48-character DB password and a cursor-signing secret into a `secrets` volume on first start, and keeps them on later starts. Postgres reads its password through `POSTGRES_PASSWORD_FILE`; the app reads `DB_PASSWORD_FILE` and `CURSOR_SECRET_FILE` and refuses to start without them. The files are mode 0440 (postgres uid 70 / app gid 10001). `down -v` regenerates both together with the data. The DB port is not published to the host. `docker compose up` still needs no setup.
8. **Docs routes** (`/api/docs`, `/api/openapi.json`) are off unless `ENABLE_DOCS=1`.
9. Every API response carries `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.

## Auth (P0)

10. **Emails** are trimmed and lowercased on register and login, stored lowercased, and returned lowercased. Register requires a basic `local@domain.tld` shape (no full RFC validation, so reserved TLDs like `.test` are accepted), max 254 characters.
11. **Passwords** are 10 to 1,024 characters on register, hashed with argon2id (m=19 MiB, t=2, p=1). The length is checked before hashing.
12. **Login body:** `email` and `password` must be non-empty strings (password at most 1,024 characters), else 400. The email's format is not checked at login: a malformed email simply fails with 401.
13. **Login rate limit** (see P-2): attempts for one email are serialized with a transaction-scoped advisory lock held through the failure count, the password check and the failure or session write, so concurrent guesses cannot exceed the limit. Keyed on the normalized email whether or not the account exists. A 429 is not itself recorded as a failure. A successful login does not clear earlier failures. Unknown emails are verified against a dummy argon2 hash so timing does not reveal whether the account exists.
14. **Login failure message** is identical for an unknown email and a wrong password: `401 unauthenticated`, "Invalid email or password."
15. **Tokens** are opaque 256-bit random strings. Only their SHA-256 is stored. Each expires 24 h after it is issued (no sliding renewal). Logout deletes only the token used for that request; other sessions of the same user stay valid.
16. **Bearer parsing:** the scheme is case-insensitive. Tokens are read only from the `Authorization` header, never from the query string or cookies.
17. **`user` objects** are exactly `{id, email, name, created_at}`. `name` is 1 to 200 characters after trimming.

## Plan conflicts (P1)

| # | Plan said | We do | Why |
|---|---|---|---|
| P-3 | P1 gate: "contract tests for sections A, O, E1-E16" (PLAN §3) | P1 gates on A, O, E1-E13 and the no-orders part of E15 (`remaining == quantity` on a fresh ticket type). E14 (sales window), the held/sold part of E15, and E16 (`quantity_below_sold`) are tested at P2, as the traceability matrix (PLAN §8) already says. The `quantity_below_sold` check itself is implemented at P1. | Those rules can only be observed once orders exist. The plan contradicts itself (§3 vs §8); the matrix is the more specific statement. |
| P-4 | E9 "any change to a cancelled event" is P3 | The `event_cancelled` checks on PATCH, publish and ticket-type writes are coded at P1, tested at P3 when the cancel route exists | Nothing can make an event cancelled before P3. |

## Orgs and members (P1)

18. **Org shape:** `{"org": {id, name, slug, created_at}}`. Org list items are the flat org fields plus the caller's `role`, ordered by when the caller joined.
19. **Org body:** `name` 1 to 200 characters after trimming. `slug` must already match `^[a-z0-9-]{3,40}$`; it is not lowercased or trimmed for you (uppercase is 400).
20. **Member shape:** exactly `{user, role}`. The member list is ordered by join time (the creator first).
21. **Add member:** `email` must be a string (else 400). It is trimmed and lowercased; if no user has it, 404. Only then is `role` checked (`owner` or `staff`, else 400). This follows the spec's priority (404 before 400).
22. **Member PATCH/DELETE ordering:** the target membership lookup (404) runs before the owner check (403), per the pipeline. So staff targeting a non-member gets 404, and staff targeting a member gets 403.
23. **Last owner:** the org row is locked (`FOR NO KEY UPDATE`) before owners are counted, so two owners demoting each other at once leave exactly one owner, and the other request gets 409 `last_owner`. An owner may demote or remove themselves while another owner remains. PATCH to the role the member already has is a 200 no-op.

## Events and ticket types (P1)

24. **Event shape:** `{"event": {id, org_id, title, description, timezone, starts_at_local, ends_at_local, starts_at, ends_at, status, cover_url, created_at}}`. `starts_at_local`/`ends_at_local` are echoed exactly as sent (`2027-03-14T10:00` stays without seconds). `cover_url` is null until a cover is uploaded.
25. **Event body:** `title` 1 to 200 characters after trimming (required), `description` optional (default `""`, max 10,000), `timezone`, `starts_at_local`, `ends_at_local` required. Local times are `YYYY-MM-DDTHH:MM` or `YYYY-MM-DDTHH:MM:SS`; offsets, `Z`, fractions or impossible dates are 400 `validation_error`. Events may be created in the past.
26. **Event PATCH:** only the fields sent change. `null` for any field is 400. `{}` is a 200 no-op. Changing only `timezone` recomputes both UTC times from the stored local strings and re-checks the DST gap and `ends_at > starts_at`. Published events may be edited.
27. **Ticket type shape:** `{id, event_id, name, price_cents, quantity, max_per_order, sales_start, sales_end, remaining, created_at}`. Event detail returns `ticket_types` oldest first, unpaginated.
28. **Ticket type body:** `name` 1 to 200 characters after trimming (required), `price_cents` and `quantity` required, `max_per_order` optional (default 10). `sales_start`/`sales_end` are optional and nullable; ISO 8601 with `Z` or an offset, and a value without an offset is UTC. If both are set, `sales_end` must be after `sales_start` (400). In PATCH, `null` clears a window bound and the order check uses the merged values. Names need not be unique.
29. **Quantity PATCH:** lowering `quantity` to exactly sold + held is allowed; below it is 409 `quantity_below_sold`. The ticket type row is locked while checking.
30. **Publish:** a published event returns 200 unchanged. A draft with no ticket types is 409 `no_ticket_types`. Publish, PATCH and ticket-type writes on a cancelled event are 409 `event_cancelled`, evaluated after body validation (400 first).
31. **Public catalogue:** `GET /api/events?org=` with an unknown or malformed slug returns an empty list. Public routes ignore the `Authorization` header entirely (an invalid token is not a 401). Public event detail has the same `{event, ticket_types}` shape as the member route.
32. **Staff adding a member with an unknown email** gets 403, not 404. The owner check runs before the body is read (pipeline step 3 before step 4), so a non-owner never learns whether an email is registered. The spec's "404 before 403" applies to resources in the path, and the body's email is not one.
33. **Concurrent mutual demotion, serialized:** the last-owner count is checked under the org lock *before* re-checking that the actor is still an owner. So the losing request always gets 409 `last_owner`, whether the two requests overlap or run one after the other. A demoted actor whose change would not hit the last-owner rule gets 403.

## Review fixes (after P1)

34. **Validation messages** name only fields the schema declares. An unknown body field is reported as "unexpected field", without its name, and every message is length-capped.
35. **Cursors** are `payload.signature`: the payload is the last `seq`, and the signature is HMAC-SHA256 (truncated to 128 bits) under the persistent cursor secret. Any cursor the server did not sign is 400. A cursor encodes only a position, so one issued by another list is accepted but simply starts at that position; the tenant filter still comes from the auth context. Cursors stop working after `down -v`, because the secret is regenerated.
36. **`limit`** ignores leading zeros: `0000001` is 1, and any all-zero value is 400.
37. **Trailing slashes** are not redirected: `/api/me/` is `404 not_found`, like any unknown route.
