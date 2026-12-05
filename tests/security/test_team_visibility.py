"""Addendum A (teams), visibility and tenancy: TA11, TA12, TA13, TA17, and R5/R6 for
the 7 team routes.

Tree (conftest.TeamOrg):  Toronto > Music > Jazz,  Toronto > Sports,  Ottawa.

Note (TA12): a non-buyer org member who can't see an order's event gets 404 on
GET, pay and cancel of that order; one who can see it gets 200 on GET and 403 on
pay/cancel (DECISIONS 68). Routes from P3/P4 (cancel event, check-in, attendees,
CSV, covers, refunds, ledger) are not covered here yet.
Note (TA17): an owner demoted to staff while in a team is restricted at once
(DECISIONS 65).
Note (R5): POST /teams checks "owner or lead of some team" (403) before the body,
then the body (400), then parent (404), then "may create here" (403) (DECISIONS 55).
So a lead with a malformed body gets 400 while plain staff get 403.
Note (R5): POST team members checks "owner or lead over this team" (403) before the
body (DECISIONS 59); DELETE team member checks "user in this team" (404) before the
403 (DECISIONS 60).
"""

from __future__ import annotations

from conftest import (
    DEFAULT_EVENT,
    DEFAULT_TICKET_TYPE,
    FUTURE_EVENT,
    TeamOrg,
    add_member,
    add_team_member,
    assert_error,
    assert_event_shape,
    assert_page,
    auth,
    cancel_order,
    create_event,
    create_order,
    create_team,
    create_ticket_type,
    delete_team,
    get_order,
    lines,
    list_team_members,
    list_teams,
    org_event_ids,
    org_order_ids,
    paid_order,
    patch_team,
    pay_order,
    post_order,
    post_team,
    post_team_member,
    random_id,
    register_user,
    remove_team_member,
    sale_event,
    staff_in_teams,
    team_url,
    walk_pages,
)

BAD_JSON = b'{"name": nope'
JSON_CT = {"Content-Type": "application/json"}


def _send(client, method, path, token=None, body=None, raw=None, headers=None):
    h = dict(headers or {})
    if token is not None:
        h.update(auth(token))
    if raw is not None:
        h.update(JSON_CT)
        return client.request(method, path, content=raw, headers=h)
    if body is not None:
        return client.request(method, path, json=body, headers=h)
    return client.request(method, path, headers=h)


def _ev(org_id, event_id, suffix=""):
    return f"/api/orgs/{org_id}/events/{event_id}{suffix}"


def _visible(client, token, org_id, event_id) -> bool:
    r = client.get(_ev(org_id, event_id), headers=auth(token))
    if r.status_code == 200:
        assert_event_shape(r.json()["event"])
        return True
    assert_error(r, 404, "not_found")
    return False


def _org_snapshot(client, t, extra_orders=()):
    """Everything about org A's events, ticket types, teams and the given orders."""
    oid, tok = t.oid, t.o_tok
    ids = org_event_ids(client, tok, oid)
    details = [client.get(_ev(oid, e), headers=auth(tok)).json() for e in ids]
    teams = list_teams(client, tok, oid)
    members = {x["id"]: list_team_members(client, tok, oid, x["id"]) for x in teams}
    orders = [get_order(client, tok, o).json() for o in extra_orders]
    return details, teams, members, orders


# --------------------------------------------------------------------------
# TA11
# --------------------------------------------------------------------------

def test_team_visibility_tree(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    add_team_member(client, o_tok, oid, t.jazz["id"], t.owner["id"], "member")
    e_none = create_event(client, o_tok, oid, title="No team")
    e_tor = create_event(client, o_tok, oid, title="Toronto", team_id=t.tor["id"])
    e_music, _ = sale_event(client, o_tok, oid, title="Music", team_id=t.music["id"])
    e_jazz = create_event(client, o_tok, oid, title="Jazz", team_id=t.jazz["id"])
    e_sports, _ = sale_event(client, o_tok, oid, title="Sports", team_id=t.sports["id"])
    e_ottawa = create_event(client, o_tok, oid, title="Ottawa", team_id=t.ottawa["id"])
    ev = {"none": e_none, "tor": e_tor, "music": e_music, "jazz": e_jazz, "sports": e_sports, "ottawa": e_ottawa}
    order = ["none", "tor", "music", "jazz", "sports", "ottawa"]
    everything = set(order)
    toronto = {"none", "tor", "music", "jazz", "sports"}
    expected = {
        "free": everything,                        # rule 3
        "lead_tor": toronto,                       # Toronto's subtree
        "mem_tor": toronto,
        "lead_music": {"none", "music", "jazz"},   # never upward (Toronto) or sideways (Sports)
        "mem_music": {"none", "music", "jazz"},
        "mem_jazz": {"none", "jazz"},
        "lead_sports": {"none", "sports"},
        "multi": {"none", "jazz", "sports"},       # union of its teams' subtrees
    }

    unknown = client.get(_ev(oid, random_id()), headers=auth(t.tok("mem_jazz")))
    assert_error(unknown, 404, "not_found")
    for name, keys in list(expected.items()) + [("__owner__", everything)]:
        tok = o_tok if name == "__owner__" else t.tok(name)
        # The list is filtered and still oldest first.
        assert org_event_ids(client, tok, oid) == [ev[k]["id"] for k in order if k in keys], name
        for k in order:
            r = client.get(_ev(oid, ev[k]["id"]), headers=auth(tok))
            if k in keys:
                assert r.status_code == 200, (name, k, r.text)
                body = r.json()
                assert set(body.keys()) == {"event", "ticket_types"}
                assert body["event"]["team_id"] == ev[k]["team_id"]
            else:
                assert_error(r, 404, "not_found")
                assert r.json() == unknown.json(), (name, k)  # indistinguishable from a missing event

    # Moving a team moves visibility with it: Sports under Music is now in mem_music's subtree.
    assert patch_team(client, o_tok, oid, t.sports["id"], {"parent_team_id": t.music["id"]}).status_code == 200
    assert _visible(client, t.tok("mem_music"), oid, e_sports["id"])
    assert not _visible(client, t.tok("mem_jazz"), oid, e_sports["id"])
    assert _visible(client, t.tok("lead_tor"), oid, e_sports["id"])
    # A new team under Jazz is covered by Music and Jazz members.
    deep = create_team(client, o_tok, oid, "Bebop", t.jazz["id"])
    e_deep = create_event(client, o_tok, oid, title="Bebop", team_id=deep["id"])
    for name, vis in (("mem_music", True), ("mem_jazz", True), ("multi", True), ("lead_sports", False),
                      ("mem_tor", True), ("free", True)):
        assert _visible(client, t.tok(name), oid, e_deep["id"]) is vis, name


# --------------------------------------------------------------------------
# TA12
# --------------------------------------------------------------------------

def test_team_invisible_404_matrix(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    s_draft = create_event(client, o_tok, oid, title="Sports draft", team_id=t.sports["id"])
    s_draft_tt = create_ticket_type(client, o_tok, oid, s_draft["id"])  # publish would succeed
    p_sports, (ps_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1000, "quantity": 50}],
                                    title="Sports live", team_id=t.sports["id"])
    p_music, (pm_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1000, "quantity": 50}],
                                   title="Music live", team_id=t.music["id"])
    buyer, b_tok = register_user(client)
    s_pending = create_order(client, b_tok, p_sports["id"], lines((ps_tt, 1)))["order"]["id"]
    s_paid = paid_order(client, b_tok, p_sports["id"], lines((ps_tt, 1)))["order"]["id"]
    m_pending = create_order(client, b_tok, p_music["id"], lines((pm_tt, 1)))["order"]["id"]
    _, ottawa_lead_tok = staff_in_teams(client, o_tok, oid, (t.ottawa, "lead"))  # a different root
    before = _org_snapshot(client, t, (s_pending, s_paid, m_pending))
    sd, ps = s_draft["id"], p_sports["id"]

    unknown_ev = client.get(_ev(oid, random_id()), headers=auth(o_tok)).json()
    unknown_order = get_order(client, o_tok, random_id()).json()

    # Staff whose teams don't cover Sports: 404 on everything that takes the event or an order of it.
    for name in ("mem_music", "lead_music", "mem_jazz", "ottawa_lead"):
        tok = ottawa_lead_tok if name == "ottawa_lead" else t.tok(name)
        cases = [
            ("GET", _ev(oid, sd), None, None),
            ("GET", _ev(oid, ps), None, None),
            ("PATCH", _ev(oid, sd), {"title": "Hijacked"}, None),
            ("PATCH", _ev(oid, ps), {"title": "Hijacked"}, None),
            ("PATCH", _ev(oid, sd), None, BAD_JSON),                 # 404 before 400
            ("PATCH", _ev(oid, sd), {"team_id": t.music["id"]}, None),  # can't pull it into its own team
            ("PATCH", _ev(oid, sd), {"team_id": None}, None),
            ("POST", _ev(oid, sd, "/publish"), None, None),
            ("POST", _ev(oid, ps, "/publish"), None, None),
            ("POST", _ev(oid, sd, "/ticket-types"), DEFAULT_TICKET_TYPE, None),
            ("POST", _ev(oid, ps, "/ticket-types"), {}, None),        # 404 before 400
            ("PATCH", _ev(oid, sd, f"/ticket-types/{s_draft_tt['id']}"), {"quantity": 1}, None),
            ("PATCH", _ev(oid, ps, f"/ticket-types/{ps_tt['id']}"), {"price_cents": 1}, None),
            ("PATCH", _ev(oid, ps, f"/ticket-types/{ps_tt['id']}"), None, BAD_JSON),
        ]
        for method, path, body, raw in cases:
            r = _send(client, method, path, token=tok, body=body, raw=raw)
            assert_error(r, 404, "not_found")
            if method == "GET":
                assert r.json() == unknown_ev
        for order_id in (s_pending, s_paid):
            for r in (get_order(client, tok, order_id),
                      pay_order(client, tok, order_id),
                      pay_order(client, tok, order_id, card="1234"),
                      _send(client, "POST", f"/api/orders/{order_id}/pay", token=tok, raw=BAD_JSON),
                      cancel_order(client, tok, order_id)):
                assert_error(r, 404, "not_found")
                assert r.json() == unknown_order

    # Visible but not allowed: 403. mem_music sees the Music event's orders but can't act on them,
    # and can't move a visible event to another team.
    mm = t.tok("mem_music")
    r = get_order(client, mm, m_pending)
    assert r.status_code == 200, r.text
    assert r.json()["order"]["id"] == m_pending
    assert_error(pay_order(client, mm, m_pending), 403, "forbidden")
    assert_error(pay_order(client, mm, m_pending, card="1234"), 403, "forbidden")
    assert_error(cancel_order(client, mm, m_pending), 403, "forbidden")
    assert_error(_send(client, "PATCH", _ev(oid, p_music["id"]), token=mm, body={"team_id": t.jazz["id"]}),
                 403, "forbidden")
    # Staff who do cover Sports (no team, Toronto, Sports, Jazz+Sports): GET 200, pay/cancel 403.
    for name in ("free", "mem_tor", "lead_sports", "multi"):
        tok = t.tok(name)
        assert _visible(client, tok, oid, sd) and _visible(client, tok, oid, ps)
        assert get_order(client, tok, s_pending).status_code == 200
        assert_error(pay_order(client, tok, s_pending), 403, "forbidden")
        assert_error(cancel_order(client, tok, s_pending), 403, "forbidden")

    # Nothing changed.
    assert _org_snapshot(client, t, (s_pending, s_paid, m_pending)) == before

    # The ones who can see it can still manage it.
    r = _send(client, "PATCH", _ev(oid, sd), token=t.tok("lead_sports"), body={"title": "Sports draft 2"})
    assert r.status_code == 200, r.text
    r = _send(client, "POST", _ev(oid, sd, "/publish"), token=t.tok("multi"))
    assert r.status_code == 200, r.text
    r = _send(client, "POST", _ev(oid, ps, "/ticket-types"), token=t.tok("mem_tor"), body=DEFAULT_TICKET_TYPE)
    assert r.status_code == 201, r.text


# --------------------------------------------------------------------------
# TA13
# --------------------------------------------------------------------------

def test_team_lists_filtered(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    events = {}
    tts = {}
    for key, team in (("none", None), ("sports", t.sports), ("music", t.music), ("jazz", t.jazz),
                      ("tor", t.tor), ("ottawa", t.ottawa)):
        extra = {"team_id": team["id"]} if team else {}
        ev, (tt,) = sale_event(client, o_tok, oid, [{"price_cents": 500, "quantity": 100}], title=key, **extra)
        events[key], tts[key] = ev, tt
    m_draft = create_event(client, o_tok, oid, title="music draft", team_id=t.music["id"])
    ev_order = ["none", "sports", "music", "jazz", "tor", "ottawa"]

    # Orders interleaved across events and buyers; some paid, some cancelled.
    buyers = [register_user(client)[1] for _ in range(3)]
    orders = []  # (key, order_id) in creation order
    i = 0
    for _ in range(2):
        for key in ("jazz", "none", "ottawa", "sports", "tor", "music"):
            tok = buyers[i % 3]
            o = create_order(client, tok, events[key]["id"], lines((tts[key], 1)))["order"]
            if i % 3 == 1:
                assert pay_order(client, tok, o["id"]).status_code == 200
            elif i % 5 == 4:
                assert cancel_order(client, tok, o["id"]).status_code == 200
            orders.append((key, o["id"]))
            i += 1

    def expect_events(keys, with_draft):
        ids = [events[k]["id"] for k in ev_order if k in keys]
        return ids + ([m_draft["id"]] if with_draft else [])

    def expect_orders(keys):
        return [oid_ for k, oid_ in orders if k in keys]

    everything = set(ev_order)
    cases = {
        "free": everything,
        "mem_tor": {"none", "sports", "music", "jazz", "tor"},
        "lead_music": {"none", "music", "jazz"},
        "mem_music": {"none", "music", "jazz"},
        "mem_jazz": {"none", "jazz"},
        "lead_sports": {"none", "sports"},
        "multi": {"none", "jazz", "sports"},
    }
    for name, keys in list(cases.items()) + [("__owner__", everything)]:
        tok = o_tok if name == "__owner__" else t.tok(name)
        exp_ev = expect_events(keys, "music" in keys)
        exp_or = expect_orders(keys)
        assert org_event_ids(client, tok, oid) == exp_ev, name
        assert org_order_ids(client, tok, oid) == exp_or, name
        # Small pages and cursors never leak a filtered item.
        for path, exp in ((f"/api/orgs/{oid}/events", exp_ev), (f"/api/orgs/{oid}/orders", exp_or)):
            pages = walk_pages(client, path, headers=auth(tok), limit=2)
            assert [x["id"] for p in pages for x in p["items"]] == exp, (name, path)
            assert all(len(p["items"]) == 2 for p in pages[:-1])
        first = assert_page(client.get(f"/api/orgs/{oid}/orders", headers=auth(tok)))
        assert len(first["items"]) == len(exp_or) and first["next_cursor"] is None

    # Leaving the last team (by the owner) un-filters the lists.
    assert remove_team_member(client, o_tok, oid, t.jazz["id"], t.uid("mem_jazz")).status_code == 204
    assert org_event_ids(client, t.tok("mem_jazz"), oid) == expect_events(everything, True)
    assert org_order_ids(client, t.tok("mem_jazz"), oid) == expect_orders(everything)


# --------------------------------------------------------------------------
# TA17
# --------------------------------------------------------------------------

def test_team_owner_public_unaffected(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    add_team_member(client, o_tok, oid, t.jazz["id"], t.owner["id"], "member")
    o2, o2_tok = register_user(client)
    add_member(client, o_tok, oid, o2["email"], "owner")
    add_team_member(client, o_tok, oid, t.sports["id"], o2["id"], "lead")

    p_none, (n_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 700, "quantity": 20}], title="Open")
    p_music, (m_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 700, "quantity": 20}],
                                  title="Music", team_id=t.music["id"])
    p_sports, (s_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 700, "quantity": 20}],
                                   title="Sports", team_id=t.sports["id"])
    p_ottawa, (o_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 0, "quantity": 20}],
                                   title="Ottawa", team_id=t.ottawa["id"])
    s_draft = create_event(client, o_tok, oid, title="Sports draft", team_id=t.sports["id"])
    all_ids = [p_none["id"], p_music["id"], p_sports["id"], p_ottawa["id"], s_draft["id"]]
    published = all_ids[:4]
    teams_of = {p_none["id"]: None, p_music["id"]: t.music["id"], p_sports["id"]: t.sports["id"],
                p_ottawa["id"]: t.ottawa["id"]}

    # Restricted staff buys tickets for events it can't see as staff: public routes and its own
    # orders and tickets are unaffected (rule 9).
    mm_user, mm = t.mem_music
    r = post_order(client, mm, p_sports["id"], lines((s_tt, 2)))
    assert r.status_code == 201, r.text
    own = r.json()["order"]
    r = get_order(client, mm, own["id"])
    assert r.status_code == 200 and r.json()["order"]["id"] == own["id"], r.text
    r = pay_order(client, mm, own["id"])
    assert r.status_code == 200, r.text
    tickets = r.json()["tickets"]
    assert len(tickets) == 2 and all(x["holder_email"] == mm_user["email"] for x in tickets)
    free_o = create_order(client, mm, p_ottawa["id"], lines((o_tt, 1)))
    assert free_o["order"]["status"] == "paid"
    cancel_me = create_order(client, mm, p_sports["id"], lines((s_tt, 1)))["order"]
    r = cancel_order(client, mm, cancel_me["id"])
    assert r.status_code == 200 and r.json()["order"]["status"] == "cancelled", r.text
    my_orders = [o["id"] for p in walk_pages(client, "/api/me/orders", headers=auth(mm)) for o in p["items"]]
    assert my_orders == [own["id"], free_o["order"]["id"], cancel_me["id"]]
    my_tickets = [x["id"] for p in walk_pages(client, "/api/me/tickets", headers=auth(mm)) for x in p["items"]]
    assert my_tickets == [x["id"] for x in tickets] + [x["id"] for x in free_o["tickets"]]
    # As staff they still can't open the Sports event.
    assert_error(client.get(_ev(oid, p_sports["id"]), headers=auth(mm)), 404, "not_found")

    # Public routes: every published event, with team_id, for anyone (anonymous, restricted staff,
    # an outsider, a bad token).
    for headers in ({}, auth(mm), auth(t.tok("mem_jazz")), auth(t.x_tok), {"Authorization": "Bearer junk"}):
        listed = assert_page(client.get("/api/events", params={"org": t.org["slug"]}, headers=headers))["items"]
        assert [e["id"] for e in listed] == published
        assert {e["id"]: e["team_id"] for e in listed} == teams_of
        for e in listed:
            assert_event_shape(e, status="published")
        for eid in published:
            r = client.get(f"/api/events/{eid}", headers=headers)
            assert r.status_code == 200, r.text
            assert r.json()["event"]["team_id"] == teams_of[eid]
        assert_error(client.get(f"/api/events/{s_draft['id']}", headers=headers), 404, "not_found")

    # Owners in teams keep full access: lists, details, edits, publish, moves, orders.
    for tok in (o_tok, o2_tok):
        assert org_event_ids(client, tok, oid) == all_ids
        for eid in all_ids:
            assert client.get(_ev(oid, eid), headers=auth(tok)).status_code == 200
        assert own["id"] in org_order_ids(client, tok, oid)
        assert get_order(client, tok, own["id"]).status_code == 200
    r = client.patch(_ev(oid, p_music["id"]), json={"title": "Music (edited)"}, headers=auth(o2_tok))
    assert r.status_code == 200, r.text
    create_ticket_type(client, o2_tok, oid, s_draft["id"])
    r = client.post(_ev(oid, s_draft["id"], "/publish"), headers=auth(o_tok))
    assert r.status_code == 200, r.text
    r = client.patch(_ev(oid, p_ottawa["id"]), json={"team_id": t.music["id"]}, headers=auth(o2_tok))
    assert r.status_code == 200 and r.json()["event"]["team_id"] == t.music["id"], r.text
    r = client.patch(_ev(oid, p_music["id"]), json={"team_id": None}, headers=auth(o_tok))
    assert r.status_code == 200 and r.json()["event"]["team_id"] is None, r.text
    # Owners still get 403 (not 404) paying someone else's order.
    assert_error(pay_order(client, o2_tok, cancel_me["id"]), 403, "forbidden")

    # An owner demoted to staff while in a team is restricted at once (DECISIONS 65).
    r = client.patch(f"/api/orgs/{oid}/members/{o2['id']}", json={"role": "staff"}, headers=auth(o_tok))
    assert r.status_code == 200, r.text
    assert org_event_ids(client, o2_tok, oid) == [p_none["id"], p_music["id"], p_sports["id"], s_draft["id"]]
    assert_error(client.get(_ev(oid, p_ottawa["id"]), headers=auth(o2_tok)), 404, "not_found")


# --------------------------------------------------------------------------
# R5 for the team routes
# --------------------------------------------------------------------------

def _team_routes(o, team, user):
    """The 7 team routes as (method, path, has_body)."""
    return [
        ("POST", f"/api/orgs/{o}/teams", True),
        ("GET", f"/api/orgs/{o}/teams", False),
        ("PATCH", f"/api/orgs/{o}/teams/{team}", True),
        ("DELETE", f"/api/orgs/{o}/teams/{team}", False),
        ("GET", f"/api/orgs/{o}/teams/{team}/members", False),
        ("POST", f"/api/orgs/{o}/teams/{team}/members", True),
        ("DELETE", f"/api/orgs/{o}/teams/{team}/members/{user}", False),
    ]


def _team_snapshot(client, token, org_id):
    teams = list_teams(client, token, org_id)
    return teams, {x["id"]: list_team_members(client, token, org_id, x["id"]) for x in teams}


def test_error_priority_matrix_teams(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    ev = create_event(client, o_tok, oid, title="Sports event", team_id=t.sports["id"])
    before = _team_snapshot(client, o_tok, oid)
    b_before = _team_snapshot(client, t.x_tok, t.org_b["id"])
    music, sports = t.music["id"], t.sports["id"]

    # 1. 401 first: no token or a bad one, whatever the ids and body.
    for ids in ((random_id(), random_id(), random_id()), (oid, music, t.uid("mem_music")),
                ("x", "y", "z"), (t.org_b["id"], t.b_team["id"], t.outsider["id"])):
        for method, path, has_body in _team_routes(*ids):
            for headers in ({}, {"Authorization": "Bearer not-a-real-token"}, {"Authorization": "Basic abc"}):
                r = _send(client, method, path, raw=BAD_JSON if has_body else None, headers=headers)
                assert_error(r, 401, "unauthenticated")
            r = _send(client, method, path + ("?limit=0" if method == "GET" else ""), headers={})
            assert_error(r, 401, "unauthenticated")

    # 2. 404: outsider on real ids with bad bodies; unknown org.
    for method, path, has_body in _team_routes(oid, music, t.uid("mem_music")):
        r = _send(client, method, path, token=t.x_tok, raw=BAD_JSON if has_body else None)
        assert_error(r, 404, "not_found")
        if method == "GET":
            assert_error(_send(client, method, path + "?limit=0", token=t.x_tok), 404, "not_found")
    for method, path, has_body in _team_routes(random_id(), music, t.uid("mem_music")):
        assert_error(_send(client, method, path, token=o_tok, raw=BAD_JSON if has_body else None), 404, "not_found")
    # Member, unknown team (random, malformed, other org's), bad body: 404 before 403 and 400.
    for team_id in (random_id(), "not-a-team", t.b_team["id"]):
        for method, path, has_body in _team_routes(oid, team_id, t.uid("mem_music"))[2:]:
            for tok in (o_tok, t.tok("free"), t.tok("lead_music")):
                r = _send(client, method, path, token=tok, raw=BAD_JSON if has_body else None)
                assert_error(r, 404, "not_found")
            if method == "GET":
                assert_error(_send(client, method, path + "?cursor=bogus", token=o_tok), 404, "not_found")
    # Removing a user who isn't in the team: 404 even for callers who couldn't remove anyone.
    for tok in (o_tok, t.tok("free"), t.tok("mem_music"), t.tok("lead_sports")):
        for uid in (t.uid("free"), random_id(), "nope", t.outsider["id"]):
            assert_error(remove_team_member(client, tok, oid, music, uid), 404, "not_found")

    # 3. 403 before 400 (and before 409).
    staff_no_rights = [t.tok("free"), t.tok("mem_music"), t.tok("mem_tor"), t.tok("multi")]
    for tok in staff_no_rights:
        # Not owner and not a lead anywhere: 403 on create before the body is read (DECISIONS 55).
        assert_error(_send(client, "POST", team_url(oid), token=tok, raw=BAD_JSON), 403, "forbidden")
        assert_error(_send(client, "POST", team_url(oid), token=tok, body={"name": ""}), 403, "forbidden")
        assert_error(post_team(client, tok, oid, "x", parent=t.b_team["id"]), 403, "forbidden")
    for tok in staff_no_rights + [t.tok("lead_music"), t.tok("lead_tor"), t.tok("lead_sports")]:
        for team in (music, sports):
            assert_error(_send(client, "PATCH", team_url(oid, team), token=tok, raw=BAD_JSON), 403, "forbidden")
            assert_error(_send(client, "PATCH", team_url(oid, team), token=tok, body={}), 403, "forbidden")
            assert_error(patch_team(client, tok, oid, team, {"parent_team_id": team}), 403, "forbidden")  # cycle
            assert_error(patch_team(client, tok, oid, team, {"parent_team_id": t.b_team["id"]}), 403, "forbidden")
            assert_error(delete_team(client, tok, oid, team), 403, "forbidden")  # Sports has an event: 403 beats 409
    for tok in staff_no_rights:
        url = team_url(oid, music, "/members")
        assert_error(_send(client, "POST", url, token=tok, raw=BAD_JSON), 403, "forbidden")
        assert_error(post_team_member(client, tok, oid, music, t.uid("lead_music"), "member"), 403, "forbidden")
        assert_error(remove_team_member(client, tok, oid, music, t.uid("mem_music")), 403, "forbidden")
    # A lead on a team outside its subtree: 403 before the body (DECISIONS 59).
    url = team_url(oid, sports, "/members")
    assert_error(_send(client, "POST", url, token=t.tok("lead_music"), raw=BAD_JSON), 403, "forbidden")
    assert_error(_send(client, "POST", url, token=t.tok("lead_music"), body={"role": 5}), 403, "forbidden")
    assert_error(post_team_member(client, t.tok("lead_music"), oid, sports, t.uid("multi")), 403, "forbidden")
    # A lead creating where it may not: 403 (with a valid body and a known parent).
    assert_error(post_team(client, t.tok("lead_music"), oid, "x", parent=sports), 403, "forbidden")
    assert_error(post_team(client, t.tok("lead_music"), oid, "x"), 403, "forbidden")

    # 4. 400: allowed caller, bad body or list params.
    for tok in (o_tok, t.tok("lead_music")):
        assert_error(_send(client, "POST", team_url(oid), token=tok, raw=BAD_JSON), 400, "validation_error")
        assert_error(_send(client, "POST", team_url(oid), token=tok, body={"name": "", "parent_team_id": music}),
                     400, "validation_error")
        assert_error(_send(client, "POST", team_url(oid, music, "/members"), token=tok, raw=BAD_JSON),
                     400, "validation_error")
        assert_error(post_team_member(client, tok, oid, music, t.uid("mem_jazz"), "boss"), 400, "validation_error")
    for bad in ({}, {"name": None}, {"bogus": 1}, {"parent_team_id": 1}):
        assert_error(patch_team(client, o_tok, oid, music, bad), 400, "validation_error")
    assert_error(_send(client, "PATCH", team_url(oid, music), token=o_tok, raw=BAD_JSON), 400, "validation_error")
    assert_error(patch_team(client, o_tok, oid, music, {"parent_team_id": music}), 400, "team_cycle")
    for tok in (o_tok, t.tok("free"), t.tok("mem_music")):
        for path in (team_url(oid), team_url(oid, music, "/members")):
            assert_error(_send(client, "GET", path + "?limit=0", token=tok), 400, "validation_error")
            assert_error(_send(client, "GET", path + "?cursor=bogus", token=tok), 400, "validation_error")

    # 5. 409 last, and only when nothing else applies.
    assert_error(post_team_member(client, o_tok, oid, music, t.uid("mem_music"), "lead"), 409, "already_member")
    assert_error(post_team_member(client, t.tok("lead_music"), oid, music, t.uid("mem_music")), 409, "already_member")
    assert_error(post_team_member(client, o_tok, oid, music, t.uid("mem_music"), "boss"), 400, "validation_error")
    assert_error(post_team_member(client, t.tok("free"), oid, music, t.uid("mem_music")), 403, "forbidden")
    assert_error(post_team_member(client, t.x_tok, oid, music, t.uid("mem_music")), 404, "not_found")
    assert_error(post_team_member(client, None, oid, music, t.uid("mem_music")), 401, "unauthenticated")
    for team in (t.tor["id"], sports):  # child teams / an event
        assert_error(delete_team(client, o_tok, oid, team), 409, "team_not_empty")
        assert_error(delete_team(client, t.tok("lead_tor"), oid, team), 403, "forbidden")
        assert_error(delete_team(client, t.x_tok, oid, team), 404, "not_found")
        assert_error(delete_team(client, None, oid, team), 401, "unauthenticated")

    # None of the failing requests changed anything (in org A or org B).
    assert _team_snapshot(client, o_tok, oid) == before
    assert _team_snapshot(client, t.x_tok, t.org_b["id"]) == b_before
    assert client.get(_ev(oid, ev["id"]), headers=auth(o_tok)).json()["event"]["team_id"] == sports


# --------------------------------------------------------------------------
# R6 for the team routes
# --------------------------------------------------------------------------

def test_cross_tenant_404_matrix_teams(client):
    t = TeamOrg(client)
    oid, bid, o_tok, x_tok = t.oid, t.org_b["id"], t.o_tok, t.x_tok
    music, b_team = t.music["id"], t.b_team["id"]
    # Org B also has a staff member in its team, and an event in that team.
    xs, xs_tok = staff_in_teams(client, x_tok, bid, (t.b_team, "lead"))
    ev_b = create_event(client, x_tok, bid, title="B event", team_id=b_team)
    ev_a = create_event(client, o_tok, oid, title="A event", team_id=music)
    before = _team_snapshot(client, o_tok, oid)
    b_before = _team_snapshot(client, x_tok, bid)
    candidate, _ = register_user(client)
    add_member(client, x_tok, bid, candidate["email"], "staff")  # a member of B only

    unknown_team = client.get(team_url(oid, random_id(), "/members"), headers=auth(o_tok)).json()
    unknown_org = client.get(team_url(random_id()), headers=auth(x_tok)).json()

    # 1. Org B's owner and lead on org A's real teams with valid bodies: 404, same as an unknown org.
    valid = {
        "POST teams": {"name": "Hijack"},
        "PATCH team": {"name": "Hijack"},
        "POST members": {"user_id": t.uid("free"), "role": "lead"},
    }
    for tok in (x_tok, xs_tok):
        cases = [
            ("POST", team_url(oid), valid["POST teams"]),
            ("POST", team_url(oid), {"name": "Hijack", "parent_team_id": music}),
            ("GET", team_url(oid), None),
            ("PATCH", team_url(oid, music), valid["PATCH team"]),
            ("PATCH", team_url(oid, music), {"parent_team_id": None}),
            ("DELETE", team_url(oid, t.ottawa["id"]), None),
            ("GET", team_url(oid, music, "/members"), None),
            ("POST", team_url(oid, music, "/members"), valid["POST members"]),
            ("DELETE", team_url(oid, music, f"/members/{t.uid('mem_music')}"), None),
        ]
        for method, path, body in cases:
            r = _send(client, method, path, token=tok, body=body)
            assert_error(r, 404, "not_found")
            assert r.json() == unknown_org

    # 2. Org B's team through org A's path (caller: A's owner and A's lead): 404, same as unknown.
    for tok in (o_tok, t.tok("lead_tor")):
        cases = [
            ("PATCH", team_url(oid, b_team), valid["PATCH team"]),
            ("DELETE", team_url(oid, b_team), None),
            ("GET", team_url(oid, b_team, "/members"), None),
            ("POST", team_url(oid, b_team, "/members"), {"user_id": t.uid("mem_music"), "role": "member"}),
            ("DELETE", team_url(oid, b_team, f"/members/{xs['id']}"), None),
        ]
        for method, path, body in cases:
            r = _send(client, method, path, token=tok, body=body)
            assert_error(r, 404, "not_found")
            assert r.json() == unknown_team
    # And org A's team through org B's path (caller: B's owner).
    for method, path, body in [
        ("PATCH", team_url(bid, music), valid["PATCH team"]),
        ("DELETE", team_url(bid, t.ottawa["id"]), None),
        ("GET", team_url(bid, music, "/members"), None),
        ("POST", team_url(bid, music, "/members"), {"user_id": xs["id"], "role": "member"}),
        ("DELETE", team_url(bid, music, f"/members/{t.uid('mem_music')}"), None),
    ]:
        assert_error(_send(client, method, path, token=x_tok, body=body), 404, "not_found")

    # 3. Ids in bodies from the other org: 404.
    assert_error(post_team(client, o_tok, oid, "x", parent=b_team), 404, "not_found")
    assert_error(post_team(client, x_tok, bid, "x", parent=music), 404, "not_found")
    assert_error(patch_team(client, o_tok, oid, music, {"parent_team_id": b_team}), 404, "not_found")
    assert_error(patch_team(client, x_tok, bid, b_team, {"parent_team_id": music}), 404, "not_found")
    for uid in (candidate["id"], xs["id"], t.outsider["id"]):  # members of B, not of A
        assert_error(post_team_member(client, o_tok, oid, music, uid, "member"), 404, "not_found")
    assert_error(post_team_member(client, x_tok, bid, b_team, t.uid("mem_music"), "member"), 404, "not_found")
    ev_body = {**DEFAULT_EVENT, **FUTURE_EVENT, "team_id": b_team}
    assert_error(client.post(f"/api/orgs/{oid}/events", json=ev_body, headers=auth(o_tok)), 404, "not_found")
    assert_error(client.post(f"/api/orgs/{oid}/events", json=ev_body, headers=auth(t.tok("free"))), 404, "not_found")
    assert_error(client.patch(_ev(oid, ev_a["id"]), json={"team_id": b_team}, headers=auth(o_tok)), 404, "not_found")
    assert_error(client.patch(_ev(bid, ev_b["id"]), json={"team_id": music}, headers=auth(x_tok)), 404, "not_found")
    # Org A's event through org B's path is 404 even for B's owner.
    assert_error(client.get(_ev(bid, ev_a["id"]), headers=auth(x_tok)), 404, "not_found")

    # 4. Each org's team list shows only its own teams; nothing changed anywhere.
    assert [x["id"] for x in list_teams(client, x_tok, bid)] == [b_team]
    assert b_team not in {x["id"] for x in list_teams(client, o_tok, oid)}
    assert _team_snapshot(client, o_tok, oid) == before
    assert _team_snapshot(client, x_tok, bid) == b_before
    assert client.get(_ev(oid, ev_a["id"]), headers=auth(o_tok)).json()["event"]["team_id"] == music
    assert client.get(_ev(bid, ev_b["id"]), headers=auth(x_tok)).json()["event"]["team_id"] == b_team
