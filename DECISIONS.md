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
7. **The DB password** has a default in `docker-compose.yml` (`POSTGRES_PASSWORD`, overridable from the environment), because the spec requires `docker compose up` with no setup and says config comes from compose env. The DB port is not published to the host.
8. **Docs routes** (`/api/docs`, `/api/openapi.json`) are off unless `ENABLE_DOCS=1`.
9. Every API response carries `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.

## Auth (P0)

10. **Emails** are trimmed and lowercased on register and login, stored lowercased, and returned lowercased. Register requires a basic `local@domain.tld` shape (no full RFC validation, so reserved TLDs like `.test` are accepted), max 254 characters.
11. **Passwords** are 10 to 1,024 characters on register, hashed with argon2id (m=19 MiB, t=2, p=1). The length is checked before hashing.
12. **Login body:** `email` and `password` must be non-empty strings (password at most 1,024 characters), else 400. The email's format is not checked at login: a malformed email simply fails with 401.
13. **Login rate limit** (see P-2): keyed on the normalized email whether or not the account exists. A 429 is not itself recorded as a failure. A successful login does not clear earlier failures. Unknown emails are verified against a dummy argon2 hash so timing does not reveal whether the account exists.
14. **Login failure message** is identical for an unknown email and a wrong password: `401 unauthenticated`, "Invalid email or password."
15. **Tokens** are opaque 256-bit random strings. Only their SHA-256 is stored. Each expires 24 h after it is issued (no sliding renewal). Logout deletes only the token used for that request; other sessions of the same user stay valid.
16. **Bearer parsing:** the scheme is case-insensitive. Tokens are read only from the `Authorization` header, never from the query string or cookies.
17. **`user` objects** are exactly `{id, email, name, created_at}`. `name` is 1 to 200 characters after trimming.
