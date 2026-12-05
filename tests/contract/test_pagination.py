"""Formats and pagination for every P1 list: R7, R9.

R9 lists: GET /api/orgs, GET /api/orgs/{id}/members, GET /api/orgs/{id}/events,
GET /api/events?org={slug} (filtered so other tests' data can't interfere).

Note (R9): "oldest first" is read as creation order (for orgs: join order, per
DECISIONS 18/20). Events are created with *decreasing* starts_at so that a list
sorted by start time instead of creation would fail.
Note (R9): a non-integer limit ("abc", "1.5") is treated as invalid input, 400.
Tampered-but-well-formed cursors are not tested; only cursors that cannot have
been issued (garbage, wrong encoding) are.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

from conftest import (
    TS_RE,
    assert_error,
    assert_page,
    auth,
    create_event,
    create_org,
    create_ticket_type,
    new_member,
    owner_with_org,
    publish,
    published_event,
    register_many,
    register_user,
    walk_pages,
)

N_ITEMS = 101  # one more than the max page size

INT_FIELDS = {"price_cents", "quantity", "max_per_order", "remaining"}
UTC_FIELDS = {"created_at", "starts_at", "ends_at", "sales_start", "sales_end"}
# Money fields that may be null: a ticket's refunded_cents is set only once it is void
# (Addendum B section 2, DECISIONS 89).
NULLABLE_CENTS = {"refunded_cents"}


def _check_formats(obj, where="body"):
    """Recursively: no floats anywhere; *_cents and counts are ints; UTC
    timestamps are `YYYY-MM-DDTHH:MM:SSZ` (local wall-clock fields excluded)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            path = f"{where}.{k}"
            if k in NULLABLE_CENTS and v is None:
                pass
            elif k.endswith("_cents") or k in INT_FIELDS:
                assert type(v) is int, f"{path} must be an integer, got {v!r}"
            elif k in UTC_FIELDS or (k.endswith("_at") and not k.endswith("_local")):
                assert v is None or (isinstance(v, str) and TS_RE.match(v)), f"{path} bad timestamp {v!r}"
            _check_formats(v, path)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _check_formats(v, f"{where}[{i}]")
    else:
        assert not isinstance(obj, float), f"{where} is a float: {obj!r}"


# --------------------------------------------------------------------------
# R7
# --------------------------------------------------------------------------

def test_money_and_time_formats(client):
    user, tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, tok, oid, "staff")
    ev = create_event(client, tok, oid, timezone="Asia/Kolkata",
                      starts_at_local="2027-06-01T19:00:00", ends_at_local="2027-06-01T21:30")
    tts = [
        create_ticket_type(client, tok, oid, ev["id"], name="Free", price_cents=0, quantity=1),
        create_ticket_type(client, tok, oid, ev["id"], name="Max", price_cents=100_000_000, quantity=1_000_000,
                           max_per_order=1000),
        create_ticket_type(client, tok, oid, ev["id"], name="Window", price_cents=1999, quantity=5,
                           sales_start="2027-01-01T00:00:00+00:00", sales_end="2027-05-31T23:59:59-04:00"),
    ]
    assert (tts[2]["sales_start"], tts[2]["sales_end"]) == ("2027-01-01T00:00:00Z", "2027-06-01T03:59:59Z")
    assert tts[1]["price_cents"] == 100_000_000 and type(tts[1]["price_cents"]) is int
    pub = publish(client, tok, oid, ev["id"])
    assert (pub["starts_at"], pub["ends_at"]) == ("2027-06-01T13:30:00Z", "2027-06-01T16:00:00Z")
    p = client.patch(f"/api/orgs/{oid}/events/{ev['id']}/ticket-types/{tts[0]['id']}",
                     json={"price_cents": 1}, headers=auth(tok))
    assert p.status_code == 200, p.text

    responses = [
        client.get("/api/me", headers=auth(tok)),
        client.get("/api/orgs", headers=auth(tok)),
        client.get(f"/api/orgs/{oid}", headers=auth(tok)),
        client.get(f"/api/orgs/{oid}/members", headers=auth(tok)),
        client.get(f"/api/orgs/{oid}/events", headers=auth(s_tok)),
        client.get(f"/api/orgs/{oid}/events/{ev['id']}", headers=auth(tok)),
        client.get("/api/events", params={"org": org["slug"]}),
        client.get(f"/api/events/{ev['id']}"),
        p,
    ]
    for r in responses:
        assert r.status_code == 200, f"{r.request.url}: {r.status_code} {r.text}"
        _check_formats(r.json(), str(r.request.url.path))
        # Raw JSON never carries money or counts with a decimal point (e.g. 2500.0).
        assert not re.search(r'"(\w+_cents|quantity|max_per_order|remaining)"\s*:\s*-?\d+[.eE]', r.text), r.text

    detail = responses[5].json()
    by_name = {t["name"]: t for t in detail["ticket_types"]}
    assert by_name["Free"]["price_cents"] == 1
    assert by_name["Max"]["price_cents"] == 100_000_000
    assert by_name["Max"]["remaining"] == 1_000_000
    assert by_name["Window"]["price_cents"] == 1999

    # created_at values are recent, whole seconds, UTC.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for ts in (org["created_at"], ev["created_at"], tts[0]["created_at"], user["created_at"]):
        assert TS_RE.match(ts)
        assert abs(datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ") - now) < timedelta(minutes=10), ts


# --------------------------------------------------------------------------
# R9
# --------------------------------------------------------------------------

def _build_orgs(client):
    _, tok = register_user(client)
    ids = [create_org(client, tok)["id"] for _ in range(N_ITEMS)]  # sequential: known order
    return "/api/orgs", auth(tok), {}, ids, lambda item: item["id"]


def _build_members(client):
    owner, tok, org = owner_with_org(client)
    users = register_many(N_ITEMS - 1)
    ids = [owner["id"]]
    for u, _ in users:  # sequential adds: known join order
        r = client.post(f"/api/orgs/{org['id']}/members", json={"email": u["email"], "role": "staff"},
                        headers=auth(tok))
        assert r.status_code == 201, r.text
        ids.append(u["id"])
    return f"/api/orgs/{org['id']}/members", auth(tok), {}, ids, lambda item: item["user"]["id"]


def _make_events(client, tok, org_id, n):
    """n events, created one by one, each starting a day *earlier* than the last."""
    base = datetime(2028, 12, 31, 18, 0)
    events = []
    for i in range(n):
        start = base - timedelta(days=i)
        events.append(create_event(client, tok, org_id, title=f"Event {i:03d}",
                                   starts_at_local=start.strftime("%Y-%m-%dT%H:%M"),
                                   ends_at_local=(start + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")))
    return events


def _build_org_events(client):
    _, tok, org = owner_with_org(client)
    ids = [e["id"] for e in _make_events(client, tok, org["id"], N_ITEMS)]
    return f"/api/orgs/{org['id']}/events", auth(tok), {}, ids, lambda item: item["id"]


def _build_public_events(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    events = _make_events(client, tok, oid, N_ITEMS)

    for ev in events:  # publish in creation order
        create_ticket_type(client, tok, oid, ev["id"])
        publish(client, tok, oid, ev["id"])
    create_event(client, tok, oid, title="Unpublished")  # a draft never shows up
    # Another org's published event never shows up either.
    _, tok2, org2 = owner_with_org(client)
    published_event(client, tok2, org2["id"])
    return "/api/events", {}, {"org": org["slug"]}, [e["id"] for e in events], lambda item: item["id"]


BUILDERS = {
    "orgs": _build_orgs,
    "members": _build_members,
    "org_events": _build_org_events,
    "public_events": _build_public_events,
}


@pytest.mark.parametrize("which", list(BUILDERS))
def test_pagination_contract(client, which):
    path, headers, base_params, expected, key = BUILDERS[which](client)
    _assert_pagination_contract(client, which, path, headers, base_params, expected, key)


def _assert_pagination_contract(client, which, path, headers, base_params, expected, key):
    assert len(expected) == N_ITEMS

    def get(**params):
        return client.get(path, params={**base_params, **params}, headers=headers)

    def ids(body):
        return [key(i) for i in body["items"]]

    # Default limit is 50, oldest first.
    first = assert_page(get())
    assert len(first["items"]) == 50, len(first["items"])
    assert ids(first) == expected[:50]
    assert isinstance(first["next_cursor"], str)
    _check_formats(first, which)

    # Following the default cursor continues where it left off.
    second = assert_page(get(cursor=first["next_cursor"]))
    assert ids(second) == expected[50:100]
    third = assert_page(get(cursor=second["next_cursor"]))
    assert ids(third) == expected[100:]
    assert third["next_cursor"] is None

    # limit=100 and anything above it gives 100.
    for limit in (100, 101, 1000, 10**9):
        page = assert_page(get(limit=limit))
        assert ids(page) == expected[:100], (limit, len(page["items"]))
        assert isinstance(page["next_cursor"], str)
        last = assert_page(get(limit=limit, cursor=page["next_cursor"]))
        assert ids(last) == expected[100:]
        assert last["next_cursor"] is None

    # limit=1 and the exact-fit case: a page ending on the last item has next_cursor null.
    one = assert_page(get(limit=1))
    assert ids(one) == expected[:1] and one["next_cursor"]
    pages = walk_pages(client, path, headers=headers, params=base_params, limit=N_ITEMS)
    assert [len(p["items"]) for p in pages] == [100, 1]

    # Walking with an odd page size returns every item exactly once, oldest first.
    pages = walk_pages(client, path, headers=headers, params=base_params, limit=7)
    walked = [key(i) for p in pages for i in p["items"]]
    assert walked == expected
    assert len(set(walked)) == len(walked)
    assert all(len(p["items"]) == 7 for p in pages[:-1])
    assert len(pages[-1]["items"]) == N_ITEMS % 7 or len(pages[-1]["items"]) == 7
    assert pages[-1]["next_cursor"] is None
    assert all(p["next_cursor"] for p in pages[:-1])

    # Cursors can be reused (they are not one-shot) and mixed with another limit.
    again = assert_page(get(cursor=pages[0]["next_cursor"], limit=3))
    assert ids(again) == expected[7:10]

    # Bad limits: 400 validation_error.
    for bad in ("0", "-1", "-100", "abc", "1.5", "1e2", "0x10", "10abc"):
        assert_error(get(limit=bad), 400, "validation_error")
    assert_error(get(limit="0", cursor=first["next_cursor"]), 400, "validation_error")

    # Cursors the server never issued: 400 validation_error.
    for bad in ("garbage!", "not-a-cursor", "%%%", "eyJmb28iOiJiYXIifQ", "AAAA", "x" * 2000,
                "' OR 1=1 --", "éé"):
        assert_error(get(cursor=bad), 400, "validation_error")
        assert_error(get(cursor=bad, limit=5), 400, "validation_error")


def test_pagination_small_lists(client):
    """Short lists: a single page with next_cursor null; limits still validated."""
    owner, tok, org = owner_with_org(client)
    oid = org["id"]
    ev, _ = published_event(client, tok, oid)
    cases = [
        ("/api/orgs", auth(tok), {}, [oid]),
        (f"/api/orgs/{oid}/members", auth(tok), {}, [owner["id"]]),
        (f"/api/orgs/{oid}/events", auth(tok), {}, [ev["id"]]),
        ("/api/events", {}, {"org": org["slug"]}, [ev["id"]]),
    ]
    for path, headers, params, expected in cases:
        for limit in (None, 1, 100):
            q = dict(params)
            if limit is not None:
                q["limit"] = limit
            body = assert_page(client.get(path, params=q, headers=headers))
            got = [i["user"]["id"] if "user" in i else i["id"] for i in body["items"]]
            assert got == expected, (path, body)
            assert body["next_cursor"] is None, (path, limit, body)
        assert_error(client.get(path, params={**params, "limit": 0}, headers=headers), 400, "validation_error")
        assert_error(client.get(path, params={**params, "cursor": "bogus"}, headers=headers),
                     400, "validation_error")

    # Empty list for a fresh user.
    _, fresh = register_user(client)
    assert assert_page(client.get("/api/orgs", headers=auth(fresh))) == {"items": [], "next_cursor": None}
    assert assert_page(client.get("/api/orgs", params={"limit": 1}, headers=auth(fresh))) == \
        {"items": [], "next_cursor": None}


# --------------------------------------------------------------------------
# R9 for the P2 lists: /me/orders, /me/tickets, /orgs/{id}/orders
# --------------------------------------------------------------------------

from conftest import (  # noqa: E402
    cancel_order,
    create_order,
    lines,
    paid_order,
    sale_event,
)


def _build_me_orders(client):
    _, tok, org = owner_with_org(client)
    ev, (tt,) = sale_event(client, tok, org["id"], [{"price_cents": 100, "quantity": 1000}])
    _, b_tok = register_user(client)
    _, other_tok = register_user(client)
    ids = []
    for i in range(N_ITEMS):
        o = create_order(client, b_tok, ev["id"], lines((tt, 1 + i % 3)))["order"]
        ids.append(o["id"])
        if i % 20 == 0:
            assert cancel_order(client, b_tok, o["id"]).status_code == 200
        if i == 50:
            create_order(client, other_tok, ev["id"], lines((tt, 1)))  # never listed
    return "/api/me/orders", auth(b_tok), {}, ids, lambda item: item["id"]


def _build_me_tickets(client):
    _, tok, org = owner_with_org(client)
    ev, (free, paid) = sale_event(client, tok, org["id"], [
        {"name": "Free", "price_cents": 0, "quantity": 1000, "max_per_order": 1000},
        {"name": "Paid", "price_cents": 250, "quantity": 1000, "max_per_order": 1000},
    ])
    _, b_tok = register_user(client)
    _, other_tok = register_user(client)
    first = create_order(client, b_tok, ev["id"], lines((free, 60)))["tickets"]
    create_order(client, other_tok, ev["id"], lines((free, 5)))  # never listed
    second = paid_order(client, b_tok, ev["id"], lines((paid, 41)))["tickets"]
    tickets = first + second
    assert len(tickets) == N_ITEMS
    return "/api/me/tickets", auth(b_tok), {}, [t["id"] for t in tickets], lambda item: item["id"]


def _build_org_orders(client):
    _, tok, org = owner_with_org(client)
    _, s_tok = new_member(client, tok, org["id"], "staff")
    e1, (t1,) = sale_event(client, tok, org["id"], [{"price_cents": 100, "quantity": 1000}])
    e2, (t2,) = sale_event(client, tok, org["id"], [{"price_cents": 0, "quantity": 1000}])
    _, x_tok, org_x = owner_with_org(client)
    ex, (tx,) = sale_event(client, x_tok, org_x["id"], [{"price_cents": 100, "quantity": 100}])
    buyers = [register_user(client)[1] for _ in range(3)]
    ids = []
    for i in range(N_ITEMS):
        ev, tt = ((e1, t1), (e2, t2))[i % 2]
        ids.append(create_order(client, buyers[i % 3], ev["id"], lines((tt, 1)))["order"]["id"])
        if i == 30:
            create_order(client, buyers[0], ex["id"], lines((tx, 1)))  # other org: never listed
    return f"/api/orgs/{org['id']}/orders", auth(s_tok), {}, ids, lambda item: item["id"]


ORDER_BUILDERS = {
    "me_orders": _build_me_orders,
    "me_tickets": _build_me_tickets,
    "org_orders": _build_org_orders,
}


@pytest.mark.parametrize("which", list(ORDER_BUILDERS))
def test_pagination_contract_orders(client, which):
    path, headers, base_params, expected, key = ORDER_BUILDERS[which](client)
    _assert_pagination_contract(client, which, path, headers, base_params, expected, key)


def test_pagination_small_lists_orders(client):
    _, tok, org = owner_with_org(client)
    ev, (tt,) = sale_event(client, tok, org["id"], [{"price_cents": 0, "quantity": 10}])
    _, b_tok = register_user(client)
    o = create_order(client, b_tok, ev["id"], lines((tt, 1)))
    _, fresh = register_user(client)
    cases = [
        ("/api/me/orders", auth(b_tok), [o["order"]["id"]]),
        ("/api/me/tickets", auth(b_tok), [o["tickets"][0]["id"]]),
        (f"/api/orgs/{org['id']}/orders", auth(tok), [o["order"]["id"]]),
        ("/api/me/orders", auth(fresh), []),
        ("/api/me/tickets", auth(fresh), []),
    ]
    for path, headers, expected in cases:
        for limit in (None, 1, 100):
            q = {} if limit is None else {"limit": limit}
            body = assert_page(client.get(path, params=q, headers=headers))
            assert [i["id"] for i in body["items"]] == expected, (path, body)
            assert body["next_cursor"] is None, (path, limit, body)
            _check_formats(body, path)
        assert_error(client.get(path, params={"limit": 0}, headers=headers), 400, "validation_error")
        assert_error(client.get(path, params={"cursor": "bogus"}, headers=headers), 400, "validation_error")


# --------------------------------------------------------------------------
# R9 for the Addendum A lists: /orgs/{id}/teams, /orgs/{id}/teams/{teamId}/members
# --------------------------------------------------------------------------

from conftest import (  # noqa: E402
    add_member,
    add_team_member,
    create_team,
    staff_in_teams,
)


def _build_teams(client):
    """101 teams, roots and children interleaved, names in *descending* order so a
    list sorted by name or by tree position instead of creation would fail."""
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    ids, parents = [], []
    for i in range(N_ITEMS):
        parent = None
        if i % 3 == 1:
            parent = ids[i - 1]                    # child of the previous team
        elif i % 3 == 2 and parents[i - 1] is not None:
            parent = parents[i - 1]                # sibling of the previous team
        t = create_team(client, tok, oid, f"Team {N_ITEMS - i:03d}", parent)
        ids.append(t["id"])
        parents.append(parent)
        if i == 40:
            _, tok2, org2 = owner_with_org(client)
            create_team(client, tok2, org2["id"], "Other org")  # never listed
    _, s_tok = staff_in_teams(client, tok, oid)  # any member may list teams
    return f"/api/orgs/{oid}/teams", auth(s_tok), {}, ids, lambda item: item["id"]


def _build_team_members(client):
    """101 members of one team (the owner first), added one by one with mixed roles."""
    owner, tok, org = owner_with_org(client)
    oid = org["id"]
    team = create_team(client, tok, oid, "Big team")
    other = create_team(client, tok, oid, "Other team")
    add_team_member(client, tok, oid, team["id"], owner["id"], "lead")
    ids = [owner["id"]]
    for i, (u, _) in enumerate(register_many(N_ITEMS - 1)):
        add_member(client, tok, oid, u["email"], "staff")
        add_team_member(client, tok, oid, team["id"], u["id"], "lead" if i % 4 == 0 else "member")
        ids.append(u["id"])
        if i % 10 == 0:
            add_team_member(client, tok, oid, other["id"], u["id"], "member")  # other team: never listed here
    _, s_tok = staff_in_teams(client, tok, oid, (other, "member"))  # any member may list any team
    return (f"/api/orgs/{oid}/teams/{team['id']}/members", auth(s_tok), {}, ids,
            lambda item: item["user"]["id"])


TEAM_BUILDERS = {
    "teams": _build_teams,
    "team_members": _build_team_members,
}


@pytest.mark.parametrize("which", list(TEAM_BUILDERS))
def test_pagination_contract_teams(client, which):
    path, headers, base_params, expected, key = TEAM_BUILDERS[which](client)
    _assert_pagination_contract(client, which, path, headers, base_params, expected, key)


def test_pagination_small_lists_teams(client):
    owner, tok, org = owner_with_org(client)
    oid = org["id"]
    team = create_team(client, tok, oid, "Solo")
    empty = create_team(client, tok, oid, "Empty", team["id"])
    add_team_member(client, tok, oid, team["id"], owner["id"], "member")
    cases = [
        (f"/api/orgs/{oid}/teams", [team["id"], empty["id"]], lambda i: i["id"]),
        (f"/api/orgs/{oid}/teams/{team['id']}/members", [owner["id"]], lambda i: i["user"]["id"]),
        (f"/api/orgs/{oid}/teams/{empty['id']}/members", [], lambda i: i["user"]["id"]),
    ]
    for path, expected, key in cases:
        for limit in (None, 2, 100, 1000):
            q = {} if limit is None else {"limit": limit}
            body = assert_page(client.get(path, params=q, headers=auth(tok)))
            assert [key(i) for i in body["items"]] == expected, (path, body)
            assert body["next_cursor"] is None, (path, limit, body)
            _check_formats(body, path)
        assert_error(client.get(path, params={"limit": 0}, headers=auth(tok)), 400, "validation_error")
        assert_error(client.get(path, params={"cursor": "bogus"}, headers=auth(tok)), 400, "validation_error")
    # A fresh org has no teams.
    _, ftok, forg = owner_with_org(client)
    assert assert_page(client.get(f"/api/orgs/{forg['id']}/teams", headers=auth(ftok))) == \
        {"items": [], "next_cursor": None}
