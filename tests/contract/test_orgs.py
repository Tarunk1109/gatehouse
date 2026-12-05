"""Orgs and members contract: O1-O8.

Note (O2): uppercase slugs are 400, not lowercased for you (DECISIONS 19).
Note (O5): an unknown email is 404 even when `role` is also invalid (DECISIONS 21).
Note (O7): the spec says mutual demotion "at the same moment" returns 409
`last_owner`; each round asserts exactly one 200 and one 409 `last_owner`.
An org-row fence ensures both authorized requests overlap before either commits.
Note (O8): staff adding a member with an *unknown* email is not tested; the
spec priority (404 before 403) and the plan pipeline (body parsed after the
role check) disagree and DECISIONS is silent.
"""

from __future__ import annotations

import random
import queue
import string
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from conftest import (
    REPO_ROOT,
    assert_error,
    assert_json,
    assert_member_shape,
    assert_org_shape,
    assert_page,
    assert_ts,
    auth,
    create_org,
    new_client,
    new_member,
    owner_with_org,
    psql,
    random_id,
    register_many,
    register_user,
    run_parallel,
    sql_literal,
    unique_email,
    unique_slug,
    unique_suffix,
    walk_pages,
)


def _members(client, token, org_id) -> list[dict]:
    items = []
    for page in walk_pages(client, f"/api/orgs/{org_id}/members", headers=auth(token), limit=100):
        items.extend(page["items"])
    return items


def _roles(client, token, org_id) -> dict[str, str]:
    return {m["user"]["id"]: m["role"] for m in _members(client, token, org_id)}


def _my_orgs(client, token) -> list[dict]:
    items = []
    for page in walk_pages(client, "/api/orgs", headers=auth(token), limit=100):
        items.extend(page["items"])
    return items


# --------------------------------------------------------------------------
# O1
# --------------------------------------------------------------------------

def test_org_create_owner(client):
    user, token = register_user(client)
    slug = unique_slug("own")
    r = client.post("/api/orgs", json={"name": "Acme Events", "slug": slug}, headers=auth(token))
    assert r.status_code == 201, f"{r.status_code} {r.text}"
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == {"org"}, body
    org = body["org"]
    assert_org_shape(org, name="Acme Events", slug=slug)
    created = assert_ts(org["created_at"])
    assert abs(created - datetime.now(timezone.utc)) < timedelta(minutes=10)

    # GET returns the same object.
    g = client.get(f"/api/orgs/{org['id']}", headers=auth(token))
    assert g.status_code == 200, f"{g.status_code} {g.text}"
    assert g.json() == {"org": org}

    # The creator is the only member, as owner.
    members = _members(client, token, org["id"])
    assert len(members) == 1, members
    assert_member_shape(members[0], user_id=user["id"], role="owner")
    assert members[0]["user"] == user

    # And the org is in the creator's list with role owner.
    mine = _my_orgs(client, token)
    assert len(mine) == 1, mine
    assert_org_shape(mine[0], name="Acme Events", slug=slug, role="owner")
    assert mine[0]["id"] == org["id"]

    # No token is 401.
    assert_error(client.post("/api/orgs", json={"name": "X", "slug": unique_slug()}),
                 401, "unauthenticated")

    # Name rules.
    for bad in ({"slug": unique_slug()}, {"name": "", "slug": unique_slug()},
                {"name": "   ", "slug": unique_slug()}, {"name": "x" * 201, "slug": unique_slug()},
                {"name": 5, "slug": unique_slug()}, {"name": None, "slug": unique_slug()},
                {"name": "Ok", "slug": unique_slug(), "extra": 1}, {}):
        assert_error(client.post("/api/orgs", json=bad, headers=auth(token)), 400, "validation_error")
    # A 200-character name is fine.
    create_org(client, token, name="n" * 200)


# --------------------------------------------------------------------------
# O2
# --------------------------------------------------------------------------

def test_slug_rules(client):
    _, token = register_user(client)
    sfx = unique_suffix(10)

    # Valid shapes.
    for slug in (f"a-{sfx}", f"{sfx}-9-x", f"0{sfx}", ("s" + sfx + "z" * 40)[:40]):
        org = create_org(client, token, slug=slug)
        assert org["slug"] == slug

    # A 3-character slug is valid (retry on the rare collision with old data).
    alphabet = string.ascii_lowercase + string.digits
    for _ in range(30):
        slug3 = "".join(random.choices(alphabet, k=3))
        r = client.post("/api/orgs", json={"name": "Three", "slug": slug3}, headers=auth(token))
        if r.status_code == 409:
            assert_error(r, 409, "slug_taken")
            continue
        assert r.status_code == 201, f"3-char slug: {r.status_code} {r.text}"
        break
    else:
        raise AssertionError("could not find a free 3-character slug in 30 tries")

    # Invalid shapes.
    bad_slugs = [
        "ab",                         # too short
        "a" * 41,                     # too long
        f"Up-{sfx}",                  # uppercase (DECISIONS 19)
        f"under_{sfx}",
        f"sp ace-{sfx}",
        f"dot.{sfx}",
        f"slash/{sfx}",
        f"café-{sfx}",
        f" lead-{sfx}",
        f"trail-{sfx} ",
        "",
        123,
        None,
        ["abc"],
    ]
    for slug in bad_slugs:
        r = client.post("/api/orgs", json={"name": "Bad", "slug": slug}, headers=auth(token))
        assert_error(r, 400, "validation_error")

    # Duplicates are 409 slug_taken, whoever asks and whatever the name.
    taken = unique_slug("dup")
    create_org(client, token, name="First", slug=taken)
    assert_error(client.post("/api/orgs", json={"name": "Second", "slug": taken}, headers=auth(token)),
                 409, "slug_taken")
    _, other = register_user(client)
    assert_error(client.post("/api/orgs", json={"name": "Third", "slug": taken}, headers=auth(other)),
                 409, "slug_taken")

    # Concurrent creation with one slug: exactly one 201, the rest 409 slug_taken.
    race_slug = unique_slug("race")

    def attempt(tok):
        with new_client() as c:
            return c.post("/api/orgs", json={"name": "Race", "slug": race_slug}, headers=auth(tok))

    results = run_parallel(attempt, [(t,) for t in [token, other] * 25])
    created = [r for r in results if r.status_code == 201]
    assert len(created) == 1, [(r.status_code, r.text[:200]) for r in results if r.status_code != 409]
    for r in results:
        if r.status_code != 201:
            assert_error(r, 409, "slug_taken")


# --------------------------------------------------------------------------
# O3
# --------------------------------------------------------------------------

def test_org_list_roles(client):
    a_user, a_tok = register_user(client)
    _, b_tok = register_user(client)

    own = create_org(client, a_tok, name="Mine")
    other = create_org(client, b_tok, name="Theirs")
    add = client.post(f"/api/orgs/{other['id']}/members",
                      json={"email": a_user["email"], "role": "staff"}, headers=auth(b_tok))
    assert add.status_code == 201, add.text
    unrelated = create_org(client, b_tok, name="Not yours")

    body = assert_page(client.get("/api/orgs", headers=auth(a_tok)))
    assert body["next_cursor"] is None
    items = body["items"]
    assert [i["id"] for i in items] == [own["id"], other["id"]], items  # join order, oldest first
    assert_org_shape(items[0], name="Mine", slug=own["slug"], role="owner")
    assert_org_shape(items[1], name="Theirs", slug=other["slug"], role="staff")
    assert unrelated["id"] not in {i["id"] for i in items}

    # Role in the list follows a role change.
    p = client.patch(f"/api/orgs/{other['id']}/members/{a_user['id']}", json={"role": "owner"},
                     headers=auth(b_tok))
    assert p.status_code == 200, p.text
    items = assert_page(client.get("/api/orgs", headers=auth(a_tok)))["items"]
    assert {i["id"]: i["role"] for i in items} == {own["id"]: "owner", other["id"]: "owner"}

    # A brand-new user has an empty list.
    _, fresh = register_user(client)
    assert assert_page(client.get("/api/orgs", headers=auth(fresh))) == {"items": [], "next_cursor": None}

    assert_error(client.get("/api/orgs"), 401, "unauthenticated")


# --------------------------------------------------------------------------
# O4
# --------------------------------------------------------------------------

def test_org_member_only(client):
    owner, o_tok, org = owner_with_org(client)
    staff, s_tok = new_member(client, o_tok, org["id"], "staff")
    _, x_tok = register_user(client)
    oid = org["id"]

    for tok in (o_tok, s_tok):
        g = client.get(f"/api/orgs/{oid}", headers=auth(tok))
        assert g.status_code == 200, g.text
        assert g.json() == {"org": org}
        body = assert_page(client.get(f"/api/orgs/{oid}/members", headers=auth(tok)))
        assert body["next_cursor"] is None
        assert [m["user"]["id"] for m in body["items"]] == [owner["id"], staff["id"]]
        assert_member_shape(body["items"][0], user_id=owner["id"], role="owner")
        assert_member_shape(body["items"][1], user_id=staff["id"], role="staff")

    # Outsider, unknown id and malformed id: all 404 not_found.
    for path in (f"/api/orgs/{oid}", f"/api/orgs/{oid}/members"):
        assert_error(client.get(path, headers=auth(x_tok)), 404, "not_found")
    for bad in (random_id(), "not-a-uuid", "1", "' OR 1=1 --"):
        assert_error(client.get(f"/api/orgs/{bad}", headers=auth(o_tok)), 404, "not_found")
        assert_error(client.get(f"/api/orgs/{bad}/members", headers=auth(o_tok)), 404, "not_found")

    # Outsider 404 is indistinguishable from an unknown org.
    a = client.get(f"/api/orgs/{oid}", headers=auth(x_tok)).json()
    b = client.get(f"/api/orgs/{random_id()}", headers=auth(x_tok)).json()
    assert a == b, (a, b)

    # No token is 401.
    assert_error(client.get(f"/api/orgs/{oid}"), 401, "unauthenticated")
    assert_error(client.get(f"/api/orgs/{oid}/members"), 401, "unauthenticated")

    # A removed member loses access.
    d = client.delete(f"/api/orgs/{oid}/members/{staff['id']}", headers=auth(o_tok))
    assert d.status_code == 204, d.text
    assert_error(client.get(f"/api/orgs/{oid}", headers=auth(s_tok)), 404, "not_found")
    assert_error(client.get(f"/api/orgs/{oid}/members", headers=auth(s_tok)), 404, "not_found")


# --------------------------------------------------------------------------
# O5
# --------------------------------------------------------------------------

def test_member_add(client):
    owner, o_tok, org = owner_with_org(client)
    oid = org["id"]
    path = f"/api/orgs/{oid}/members"

    # Owner adds an existing user as staff: 201 {user, role}.
    u1, _ = register_user(client)
    r = client.post(path, json={"email": u1["email"], "role": "staff"}, headers=auth(o_tok))
    assert r.status_code == 201, f"{r.status_code} {r.text}"
    assert_json(r)
    assert_member_shape(r.json(), user_id=u1["id"], role="staff")
    assert r.json()["user"] == u1

    # Email lookup is case-insensitive.
    u2, u2_tok = register_user(client)
    r = client.post(path, json={"email": u2["email"].upper(), "role": "owner"}, headers=auth(o_tok))
    assert r.status_code == 201, f"{r.status_code} {r.text}"
    assert_member_shape(r.json(), user_id=u2["id"], role="owner")

    # The new owner can manage members too.
    u3, _ = register_user(client)
    r = client.post(path, json={"email": u3["email"], "role": "staff"}, headers=auth(u2_tok))
    assert r.status_code == 201, f"{r.status_code} {r.text}"

    assert _roles(client, o_tok, oid) == {
        owner["id"]: "owner", u1["id"]: "staff", u2["id"]: "owner", u3["id"]: "staff",
    }

    # Unknown email: 404 (also when the role is invalid, DECISIONS 21).
    ghost = unique_email("ghost")
    assert_error(client.post(path, json={"email": ghost, "role": "staff"}, headers=auth(o_tok)),
                 404, "not_found")
    assert_error(client.post(path, json={"email": ghost, "role": "boss"}, headers=auth(o_tok)),
                 404, "not_found")

    # Already a member, whatever the role: 409 already_member.
    for email, role in ((u1["email"], "staff"), (u1["email"], "owner"),
                        (owner["email"], "staff"), (owner["email"], "owner"),
                        (u2["email"].upper(), "staff")):
        assert_error(client.post(path, json={"email": email, "role": role}, headers=auth(o_tok)),
                     409, "already_member")

    # Body validation (existing, non-member user).
    u4, _ = register_user(client)
    for bad in ({"email": u4["email"], "role": "admin"}, {"email": u4["email"], "role": "OWNER"},
                {"email": u4["email"]}, {"role": "staff"}, {"email": 5, "role": "staff"},
                {"email": u4["email"], "role": None}, {"email": u4["email"], "role": "staff", "x": 1},
                {}):
        assert_error(client.post(path, json=bad, headers=auth(o_tok)), 400, "validation_error")
    r = client.post(path, content=b"{not json", headers={**auth(o_tok), "Content-Type": "application/json"})
    assert_error(r, 400, "validation_error")

    # Staff: 403. Outsider: 404. No token: 401. Nothing was added.
    s_user, s_tok = new_member(client, o_tok, oid, "staff")
    assert_error(client.post(path, json={"email": u4["email"], "role": "staff"}, headers=auth(s_tok)),
                 403, "forbidden")
    _, x_tok = register_user(client)
    assert_error(client.post(path, json={"email": u4["email"], "role": "staff"}, headers=auth(x_tok)),
                 404, "not_found")
    assert_error(client.post(path, json={"email": u4["email"], "role": "staff"}), 401, "unauthenticated")
    assert u4["id"] not in _roles(client, o_tok, oid)


# --------------------------------------------------------------------------
# O6
# --------------------------------------------------------------------------

def test_member_missing_404(client):
    owner, o_tok, org = owner_with_org(client)
    oid = org["id"]
    stranger, _ = register_user(client)

    # A member of a different org is still not a member here.
    _, b_tok, org_b = owner_with_org(client)
    b_member, _ = new_member(client, b_tok, org_b["id"], "staff")

    # A former member.
    former, _ = new_member(client, o_tok, oid, "staff")
    assert client.delete(f"/api/orgs/{oid}/members/{former['id']}", headers=auth(o_tok)).status_code == 204

    for uid in (stranger["id"], b_member["id"], former["id"], random_id(), "nope", "0"):
        p = client.patch(f"/api/orgs/{oid}/members/{uid}", json={"role": "staff"}, headers=auth(o_tok))
        assert_error(p, 404, "not_found")
        d = client.delete(f"/api/orgs/{oid}/members/{uid}", headers=auth(o_tok))
        assert_error(d, 404, "not_found")

    # Deleting twice: second is 404.
    m, _ = new_member(client, o_tok, oid, "staff")
    assert client.delete(f"/api/orgs/{oid}/members/{m['id']}", headers=auth(o_tok)).status_code == 204
    assert_error(client.delete(f"/api/orgs/{oid}/members/{m['id']}", headers=auth(o_tok)), 404, "not_found")

    # Nothing changed for the owner; the member list is just the owner.
    assert _roles(client, o_tok, oid) == {owner["id"]: "owner"}


# --------------------------------------------------------------------------
# O7
# --------------------------------------------------------------------------

def _warm(c, tok):
    """Open the keep-alive connection before the race starts."""
    assert c.get("/api/me", headers=auth(tok)).status_code == 200


@contextmanager
def _hold_org_row(org_id):
    """Fence O7's concurrent service calls without changing membership data."""
    process = subprocess.Popen(
        ["docker", "compose", "exec", "-T", "db", "psql", "-U", "gatehouse",
         "-d", "gatehouse", "-qAt", "-v", "ON_ERROR_STOP=1"],
        cwd=REPO_ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
    )
    ready = queue.Queue()
    try:
        process.stdin.write(
            "BEGIN;\nSELECT pg_backend_pid() FROM organizations"
            f" WHERE id = {sql_literal(org_id)} FOR NO KEY UPDATE;\n"
        )
        process.stdin.flush()
        reader = threading.Thread(target=lambda: ready.put(process.stdout.readline()), daemon=True)
        reader.start()
        line = ready.get(timeout=10).strip()
        assert line.isdigit(), "O7: org-row fence did not acquire its lock"
        yield int(line)
        process.stdin.write("COMMIT;\n")
        process.stdin.flush()
    finally:
        if process.poll() is None:
            # Closing the connection also rolls back if a precondition assertion failed.
            process.stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        process.stdout.close()
        process.stderr.close()
    assert process.returncode == 0, "O7: org-row fence transaction failed"


def _wait_for_two_org_waiters(fence_pid, futures):
    """Include tuple-lock waiters blocked indirectly by the first row waiter."""
    deadline = time.monotonic() + 3.5  # Release before the application's 5s lock timeout.
    while True:
        count = int(psql(
            "WITH RECURSIVE blocked(pid) AS ("
            f" SELECT pid FROM pg_stat_activity WHERE {int(fence_pid)} = ANY(pg_blocking_pids(pid))"
            " UNION SELECT activity.pid FROM pg_stat_activity activity JOIN blocked parent"
            " ON parent.pid = ANY(pg_blocking_pids(activity.pid)))"
            " SELECT count(DISTINCT activity.pid) FROM pg_stat_activity activity"
            " JOIN blocked USING (pid) WHERE activity.wait_event_type = 'Lock'"
            " AND activity.query ILIKE '%org%'"
            " AND activity.query ILIKE '%FOR NO KEY UPDATE%'"
        ).strip())
        if count >= 2:
            return
        assert not any(future.done() for future in futures), (
            "O7: a mutual demotion finished before both authorized requests reached the fence"
        )
        assert time.monotonic() < deadline, (
            f"O7: expected two concurrent org-row lock waiters, observed {count}"
        )
        time.sleep(0.025)


def test_last_owner_race(client):
    owner, o_tok, org = owner_with_org(client)
    oid = org["id"]
    me = f"/api/orgs/{oid}/members/{owner['id']}"

    # Sole owner cannot demote or remove themselves.
    assert_error(client.patch(me, json={"role": "staff"}, headers=auth(o_tok)), 409, "last_owner")
    assert_error(client.delete(me, headers=auth(o_tok)), 409, "last_owner")
    # PATCH to the same role is a 200 no-op (DECISIONS 23).
    r = client.patch(me, json={"role": "owner"}, headers=auth(o_tok))
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert_member_shape(r.json(), user_id=owner["id"], role="owner")

    # Staff members do not count as owners.
    staff, _ = new_member(client, o_tok, oid, "staff")
    assert_error(client.patch(me, json={"role": "staff"}, headers=auth(o_tok)), 409, "last_owner")

    # With a second owner, the first may step down; then the second is the last owner.
    second, sec_tok = new_member(client, o_tok, oid, "owner")
    r = client.patch(me, json={"role": "staff"}, headers=auth(o_tok))
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert_member_shape(r.json(), user_id=owner["id"], role="staff")
    sec = f"/api/orgs/{oid}/members/{second['id']}"
    assert_error(client.patch(sec, json={"role": "staff"}, headers=auth(sec_tok)), 409, "last_owner")
    assert_error(client.delete(sec, headers=auth(sec_tok)), 409, "last_owner")
    assert _roles(client, sec_tok, oid) == {owner["id"]: "staff", staff["id"]: "staff", second["id"]: "owner"}

    # Removing an owner while another owner remains is fine.
    r = client.patch(me, json={"role": "owner"}, headers=auth(sec_tok))
    assert r.status_code == 200, r.text
    d = client.delete(sec, headers=auth(o_tok))
    assert d.status_code == 204, f"{d.status_code} {d.text}"
    assert d.content == b""
    assert_error(client.delete(me, headers=auth(o_tok)), 409, "last_owner")

    # Concurrent mutual demotion, 10 rounds on fresh orgs.
    pairs = register_many(20)
    failures = []
    for rnd in range(10):
        (a, a_tok), (b, b_tok) = pairs[2 * rnd], pairs[2 * rnd + 1]
        rorg = create_org(client, a_tok)
        rid = rorg["id"]
        r = client.post(f"/api/orgs/{rid}/members", json={"email": b["email"], "role": "owner"},
                        headers=auth(a_tok))
        assert r.status_code == 201, r.text

        ca, cb = new_client(), new_client()
        try:
            _warm(ca, a_tok)
            _warm(cb, b_tok)
            with ThreadPoolExecutor(max_workers=2) as pool:
                with _hold_org_row(rid) as fence_pid:
                    futures = [
                        pool.submit(c.patch, f"/api/orgs/{rid}/members/{target}",
                                    json={"role": "staff"}, headers=auth(tok))
                        for c, tok, target in [(ca, a_tok, b["id"]), (cb, b_tok, a["id"])]
                    ]
                    _wait_for_two_org_waiters(fence_pid, futures)
                res = [future.result(timeout=30) for future in futures]
        finally:
            ca.close()
            cb.close()

        codes = sorted(r.status_code for r in res)
        roles = _roles(client, a_tok, rid)  # both stay members, either can read
        owners = [u for u, role in roles.items() if role == "owner"]
        if len(owners) != 1:
            failures.append(f"round {rnd}: {len(owners)} owners left; responses "
                            f"{[(r.status_code, r.text[:200]) for r in res]}")
            continue
        if codes != [200, 409]:
            failures.append(f"round {rnd}: expected one 200 and one 409, got "
                            f"{[(r.status_code, r.text[:200]) for r in res]}")
            continue
        loser = res[0] if res[0].status_code == 409 else res[1]
        assert_error(loser, 409, "last_owner")
        winner_idx = 0 if res[0].status_code == 200 else 1
        # The winner is the one who is still owner.
        assert owners == [(a, b)[winner_idx]["id"]], (owners, rnd)
    assert not failures, "\n".join(failures)


def test_last_owner_race_mass_self_demotion(client):
    """50 owners each demote themselves at once: 49 succeed, exactly one owner remains."""
    owner, o_tok, org = owner_with_org(client)
    oid = org["id"]
    others = register_many(49)
    for u, _ in others:
        r = client.post(f"/api/orgs/{oid}/members", json={"email": u["email"], "role": "owner"},
                        headers=auth(o_tok))
        assert r.status_code == 201, r.text
    everyone = [(owner, o_tok)] + others

    def demote_self(u, tok):
        with new_client() as c:
            return c.patch(f"/api/orgs/{oid}/members/{u['id']}", json={"role": "staff"}, headers=auth(tok))

    res = run_parallel(demote_self, everyone)
    ok = [r for r in res if r.status_code == 200]
    rest = [r for r in res if r.status_code != 200]
    assert len(ok) == 49 and len(rest) == 1, [(r.status_code, r.text[:200]) for r in rest]
    assert_error(rest[0], 409, "last_owner")

    survivor_tok = everyone[[r.status_code for r in res].index(409)][1]
    roles = _roles(client, survivor_tok, oid)
    assert len(roles) == 50
    assert sum(1 for role in roles.values() if role == "owner") == 1, roles


def test_last_owner_race_mutual_delete(client):
    """Two owners removing each other at once leave exactly one owner."""
    pairs = register_many(10)
    for rnd in range(5):
        (a, a_tok), (b, b_tok) = pairs[2 * rnd], pairs[2 * rnd + 1]
        rorg = create_org(client, a_tok)
        rid = rorg["id"]
        assert client.post(f"/api/orgs/{rid}/members", json={"email": b["email"], "role": "owner"},
                           headers=auth(a_tok)).status_code == 201
        def remove(tok, target):
            with new_client() as c:
                return c.delete(f"/api/orgs/{rid}/members/{target}", headers=auth(tok))

        res = run_parallel(remove, [(a_tok, b["id"]), (b_tok, a["id"])])
        codes = [r.status_code for r in res]
        assert codes.count(204) == 1, [(r.status_code, r.text[:200]) for r in res]
        survivor_tok = a_tok if codes[0] == 204 else b_tok
        roles = _roles(client, survivor_tok, rid)
        assert list(roles.values()) == ["owner"], roles
        loser = res[1] if codes[0] == 204 else res[0]
        # The loser was either refused as last owner, or is no longer a member at all.
        assert loser.status_code in (409, 404), loser.text
        if loser.status_code == 409:
            assert_error(loser, 409, "last_owner")
        else:
            assert_error(loser, 404, "not_found")


# --------------------------------------------------------------------------
# O8
# --------------------------------------------------------------------------

def test_staff_member_mgmt_403(client):
    owner, o_tok, org = owner_with_org(client)
    oid = org["id"]
    staff, s_tok = new_member(client, o_tok, oid, "staff")
    peer, _ = new_member(client, o_tok, oid, "staff")
    candidate, _ = register_user(client)
    before = _roles(client, o_tok, oid)

    # Staff can read the member list.
    assert_page(client.get(f"/api/orgs/{oid}/members", headers=auth(s_tok)))

    cases = [
        ("POST", f"/api/orgs/{oid}/members", {"email": candidate["email"], "role": "staff"}),
        ("POST", f"/api/orgs/{oid}/members", {"email": candidate["email"], "role": "owner"}),
        ("POST", f"/api/orgs/{oid}/members", {"bogus": True}),
        ("PATCH", f"/api/orgs/{oid}/members/{owner['id']}", {"role": "staff"}),
        ("PATCH", f"/api/orgs/{oid}/members/{peer['id']}", {"role": "owner"}),
        ("PATCH", f"/api/orgs/{oid}/members/{staff['id']}", {"role": "owner"}),  # self-promotion
        ("PATCH", f"/api/orgs/{oid}/members/{peer['id']}", {"role": "nonsense"}),
        ("DELETE", f"/api/orgs/{oid}/members/{owner['id']}", None),
        ("DELETE", f"/api/orgs/{oid}/members/{peer['id']}", None),
        ("DELETE", f"/api/orgs/{oid}/members/{staff['id']}", None),  # self-removal
    ]
    for method, path, body in cases:
        kwargs = {"headers": auth(s_tok)}
        if body is not None:
            kwargs["json"] = body
        r = client.request(method, path, **kwargs)
        assert_error(r, 403, "forbidden")

    # A non-member target is 404 even for staff (lookup before role check, DECISIONS 22).
    assert_error(client.patch(f"/api/orgs/{oid}/members/{candidate['id']}", json={"role": "staff"},
                              headers=auth(s_tok)), 404, "not_found")
    assert_error(client.delete(f"/api/orgs/{oid}/members/{random_id()}", headers=auth(s_tok)),
                 404, "not_found")

    # Nothing changed.
    assert _roles(client, o_tok, oid) == before
