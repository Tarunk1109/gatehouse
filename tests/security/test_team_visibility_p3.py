"""Addendum A (teams) for the P3 routes: TA19, TA20, TA12 (P3 extension), TA23, TA24, TA25.

Tree (conftest.TeamOrg):  Toronto > Music > Jazz,  Toronto > Sports,  Ottawa.

Note (TA19): refund check order is org 404 > order's event not covered 404 >
neither owner nor lead of the order's event 403 > body 400 (DECISIONS 73). A lead
"leads" an event in the subtree of a team where it is lead *now*; nobody leads a
no-team event, so refunds on those are owner-only (DECISIONS 61, 69).
Note (TA20): a lead's ledger has the entries whose order's event it leads now
(the event's current team), and `summary` covers exactly those; staff who lead
nothing (including former leads) get 403; a lead with no led events gets an
empty ledger with a zero summary (DECISIONS 61, 77).
Note (TA12): cancel is owner-only, so any visible staff gets 403 there; check-in
is allowed for any staff who can see the event.
Note (TA23): GET /orgs/{id}/orders is strictly filtered, even for orders the staff
member placed (DECISIONS 84).
Note (TA24): team_id "" is 404 like any malformed id; only null means no team
(DECISIONS 85).
Note (TA25): on event create/PATCH, body validation (400) comes before the
team_id lookup (404) and the team permission (403) (DECISIONS 86). An event id
in the path that the caller can't see is still 404 first.
"""

from __future__ import annotations

from conftest import (
    DEFAULT_EVENT,
    FUTURE_EVENT,
    TeamOrg,
    add_team_member,
    assert_error,
    assert_ledger_page,
    auth,
    cancel_event,
    check_in,
    create_event,
    create_order,
    create_team,
    get_ledger,
    get_order,
    join,
    ledger_all,
    lines,
    list_me_orders,
    list_me_tickets,
    org_event_ids,
    org_order_ids,
    paid_order,
    pay_order,
    post_refund,
    random_id,
    register_user,
    remove_team_member,
    sale_event,
    staff_in_teams,
    summary_of,
)

BAD_JSON = b'{"ticket_ids": nope'
EVENT_KEYS_ORDER = ["none", "tor", "music", "jazz", "sports", "ottawa"]


def _ev(org_id, event_id, suffix=""):
    return f"/api/orgs/{org_id}/events/{event_id}{suffix}"


def _team_events(client, t, prices=None, qty=50):
    """One published event per key (no team, Toronto, Music, Jazz, Sports, Ottawa)."""
    teams = {"none": None, "tor": t.tor, "music": t.music, "jazz": t.jazz, "sports": t.sports,
             "ottawa": t.ottawa}
    events, tts = {}, {}
    for i, key in enumerate(EVENT_KEYS_ORDER):
        extra = {"team_id": teams[key]["id"]} if teams[key] else {}
        price = (prices or {}).get(key, 1000)
        ev, (tt,) = sale_event(client, t.o_tok, t.oid, [{"price_cents": price, "quantity": qty}],
                               title=f"{key} event", **extra)
        events[key], tts[key] = ev, tt
    return events, tts


def _raw_refund(client, tok, org_id, order_id):
    return client.post(f"/api/orgs/{org_id}/orders/{order_id}/refunds", content=BAD_JSON,
                       headers={**auth(tok), "Content-Type": "application/json", "Idempotency-Key": "k-raw"})


# --------------------------------------------------------------------------
# TA19
# --------------------------------------------------------------------------

def test_lead_refunds(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    events, tts = _team_events(client, t)
    _, b_tok = register_user(client)
    orders = {k: paid_order(client, b_tok, events[k]["id"], lines((tts[k], 8))) for k in EVENT_KEYS_ORDER}
    next_ticket = {k: 0 for k in EVENT_KEYS_ORDER}
    unknown = post_refund(client, o_tok, oid, random_id(), [random_id()])
    assert_error(unknown, 404, "not_found")

    led = {
        "lead_music": {"music", "jazz"},
        "lead_tor": {"tor", "music", "jazz", "sports"},
        "lead_sports": {"sports"},
    }
    visible = {
        "lead_music": {"none", "music", "jazz"},
        "lead_tor": {"none", "tor", "music", "jazz", "sports"},
        "lead_sports": {"none", "sports"},
        "mem_music": {"none", "music", "jazz"},
        "mem_jazz": {"none", "jazz"},
        "mem_tor": {"none", "tor", "music", "jazz", "sports"},
        "multi": {"none", "jazz", "sports"},
        "free": set(EVENT_KEYS_ORDER),
    }
    successes = {k: 0 for k in EVENT_KEYS_ORDER}

    for name, sees in visible.items():
        tok = t.tok(name)
        for key in EVENT_KEYS_ORDER:
            order = orders[key]
            order_id = order["order"]["id"]
            ticket = order["tickets"][next_ticket[key]]
            r = post_refund(client, tok, oid, order_id, [ticket])
            if key not in sees:
                assert_error(r, 404, "not_found")
                assert r.json() == unknown.json(), (name, key)
                assert_error(_raw_refund(client, tok, oid, order_id), 404, "not_found")
            elif key in led.get(name, set()):
                assert r.status_code == 201, (name, key, r.text)
                assert r.json()["refund"]["ticket_ids"] == [ticket["id"]]
                next_ticket[key] += 1
                successes[key] += 1
            else:
                assert_error(r, 403, "forbidden")                  # covered but not led
                assert_error(_raw_refund(client, tok, oid, order_id), 403, "forbidden")
                assert_error(post_refund(client, tok, oid, order_id, [ticket], key=None), 403, "forbidden")

    # The owner refunds anywhere, including no-team events.
    for key in EVENT_KEYS_ORDER:
        order = orders[key]
        r = post_refund(client, o_tok, oid, order["order"]["id"], [order["tickets"][next_ticket[key]]])
        assert r.status_code == 201, (key, r.text)
        next_ticket[key] += 1
        successes[key] += 1
    # Another org's owner: 404.
    for key in EVENT_KEYS_ORDER:
        r = post_refund(client, t.x_tok, oid, orders[key]["order"]["id"], orders[key]["tickets"][-1:])
        assert_error(r, 404, "not_found")

    assert successes == {"none": 1, "tor": 2, "music": 3, "jazz": 3, "sports": 3, "ottawa": 1}
    for key in EVENT_KEYS_ORDER:
        g = get_order(client, b_tok, orders[key]["order"]["id"]).json()
        assert [x["status"] for x in g["tickets"]].count("void") == successes[key], key
    entries, _ = ledger_all(client, o_tok, oid)
    refunds = [e for e in entries if e["type"] == "refund"]
    assert len(refunds) == sum(successes.values())

    # Lead status is "right now": a lead added as a mere member elsewhere can't refund there,
    # and once removed from its last team (by the owner) it leads nothing.
    add_team_member(client, o_tok, oid, t.ottawa["id"], t.uid("lead_music"), "member")
    o_ott = orders["ottawa"]
    assert_error(post_refund(client, t.tok("lead_music"), oid, o_ott["order"]["id"], o_ott["tickets"][-1:]),
                 403, "forbidden")
    assert remove_team_member(client, o_tok, oid, t.music["id"], t.uid("lead_music")).status_code == 204
    o_mus = orders["music"]
    assert_error(post_refund(client, t.tok("lead_music"), oid, o_mus["order"]["id"], o_mus["tickets"][-1:]),
                 404, "not_found")                                  # Music is no longer covered
    assert remove_team_member(client, o_tok, oid, t.ottawa["id"], t.uid("lead_music")).status_code == 204
    assert_error(post_refund(client, t.tok("lead_music"), oid, o_mus["order"]["id"], o_mus["tickets"][-1:]),
                 403, "forbidden")                                  # no team: sees all, leads nothing
    # A lead of an ancestor added later can refund the descendant's event.
    _, new_lead = staff_in_teams(client, o_tok, oid, (t.tor, "lead"))
    r = post_refund(client, new_lead, oid, o_mus["order"]["id"], o_mus["tickets"][-1:])
    assert r.status_code == 201, r.text


# --------------------------------------------------------------------------
# TA20
# --------------------------------------------------------------------------

def test_lead_ledger(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    prices = {"none": 100, "tor": 200, "music": 300, "jazz": 400, "sports": 500, "ottawa": 600}
    events, tts = _team_events(client, t, prices=prices)
    by_id = {events[k]["id"]: k for k in EVENT_KEYS_ORDER}
    _, b_tok = register_user(client)
    orders = {}
    for rnd in range(2):
        for key in ("jazz", "none", "ottawa", "sports", "tor", "music"):
            orders[(key, rnd)] = paid_order(client, b_tok, events[key]["id"], lines((tts[key], 2)))
    for key in ("music", "sports", "none", "ottawa", "jazz"):
        o = orders[(key, 0)]
        r = post_refund(client, o_tok, oid, o["order"]["id"], o["tickets"][:1])
        assert r.status_code == 201, r.text
    _, ottawa_lead = staff_in_teams(client, o_tok, oid, (t.ottawa, "lead"))
    empty_team = create_team(client, o_tok, oid, "Empty", t.ottawa["id"])
    _, empty_lead = staff_in_teams(client, o_tok, oid, (empty_team, "lead"))

    all_entries, all_summary = ledger_all(client, o_tok, oid)
    assert len(all_entries) == 12 + 5
    assert {by_id[e["event_id"]] for e in all_entries} == set(EVENT_KEYS_ORDER)
    assert all_summary == summary_of(all_entries)

    def expect(keys):
        return [e for e in all_entries if by_id[e["event_id"]] in keys]

    cases = {
        t.tok("lead_music"): {"music", "jazz"},
        t.tok("lead_tor"): {"tor", "music", "jazz", "sports"},
        t.tok("lead_sports"): {"sports"},
        ottawa_lead: {"ottawa"},
        empty_lead: set(),
    }
    for tok, keys in cases.items():
        want = expect(keys)
        assert "none" not in keys
        for limit in (None, 1, 3, 100):
            entries, summary = ledger_all(client, tok, oid, limit=limit)
            assert entries == want, (keys, limit)
            assert summary == summary_of(want), (keys, summary)
        first = assert_ledger_page(get_ledger(client, tok, oid, limit=1))
        assert first["summary"] == summary_of(want)
        assert first["items"] == want[:1]
    assert ledger_all(client, empty_lead, oid) == ([], {"gross_cents": 0, "refunded_cents": 0, "net_cents": 0, "fees_cents": 0, "tax_cents": 0})

    # Staff who lead nothing: 403, even with bad list params. Outsiders: 404.
    for name in ("free", "mem_music", "mem_tor", "mem_jazz", "multi"):
        for params in ({}, {"limit": 0}, {"cursor": "bogus"}):
            assert_error(get_ledger(client, t.tok(name), oid, **params), 403, "forbidden")
    assert_error(get_ledger(client, t.x_tok, oid), 404, "not_found")
    # A lead with a bad limit or cursor: 400.
    assert_error(get_ledger(client, t.tok("lead_music"), oid, limit=0), 400, "validation_error")
    assert_error(get_ledger(client, t.tok("lead_music"), oid, cursor="bogus"), 400, "validation_error")

    # Moving an event moves its entries with it, from the next request.
    r = client.patch(_ev(oid, events["sports"]["id"]), json={"team_id": t.music["id"]}, headers=auth(o_tok))
    assert r.status_code == 200, r.text
    want = expect({"music", "jazz", "sports"})
    entries, summary = ledger_all(client, t.tok("lead_music"), oid, limit=2)
    assert entries == want and summary == summary_of(want)
    # lead_sports still leads Sports (now empty of events): 200, empty, zero summary.
    assert ledger_all(client, t.tok("lead_sports"), oid) == \
        ([], {"gross_cents": 0, "refunded_cents": 0, "net_cents": 0, "fees_cents": 0, "tax_cents": 0})
    # Removed from its last team by the owner, a former lead gets 403.
    assert remove_team_member(client, o_tok, oid, t.sports["id"], t.uid("lead_sports")).status_code == 204
    assert_error(get_ledger(client, t.tok("lead_sports"), oid), 403, "forbidden")
    # The owner's view never changes.
    assert ledger_all(client, o_tok, oid) == (all_entries, all_summary)


# --------------------------------------------------------------------------
# TA12 (P3 routes)
# --------------------------------------------------------------------------

def test_team_invisible_404_matrix_p3(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    p_sports, (ps_tt, ps_one) = sale_event(client, o_tok, oid, [
        {"name": "GA", "price_cents": 1000, "quantity": 50},
        {"name": "One", "price_cents": 1000, "quantity": 1},
    ], title="Sports live", team_id=t.sports["id"])
    p_music, (pm_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1000, "quantity": 50}],
                                   title="Music live", team_id=t.music["id"])
    _, b_tok = register_user(client)
    s_paid = paid_order(client, b_tok, p_sports["id"], lines((ps_tt, 4)))
    m_paid = paid_order(client, b_tok, p_music["id"], lines((pm_tt, 2)))
    paid_order(client, b_tok, p_sports["id"], lines((ps_one, 1)))          # sells "One" out
    _, ottawa_lead = staff_in_teams(client, o_tok, oid, (t.ottawa, "lead"))
    ps, sid = p_sports["id"], s_paid["order"]["id"]
    code = s_paid["tickets"][0]["code"]

    unknown_refund = post_refund(client, o_tok, oid, random_id(), [random_id()]).json()
    unknown_cancel = cancel_event(client, o_tok, oid, random_id()).json()
    unknown_checkin = check_in(client, o_tok, oid, random_id(), "x").json()

    def snapshot():
        g = get_order(client, b_tok, sid).json()
        ev = client.get(_ev(oid, ps), headers=auth(o_tok)).json()
        return g, ev, ledger_all(client, o_tok, oid)

    before = snapshot()

    # Staff whose teams don't cover Sports: 404 on refund, cancel and check-in, even with bad input.
    for tok in (t.tok("mem_music"), t.tok("lead_music"), t.tok("mem_jazz"), ottawa_lead):
        r = post_refund(client, tok, oid, sid, s_paid["tickets"][:1])
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_refund
        assert_error(post_refund(client, tok, oid, sid, s_paid["tickets"][:1], key=None), 404, "not_found")
        assert_error(_raw_refund(client, tok, oid, sid), 404, "not_found")
        r = cancel_event(client, tok, oid, ps)
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_cancel
        r = check_in(client, tok, oid, ps, code)
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_checkin
        assert_error(check_in(client, tok, oid, ps, body={}), 404, "not_found")
        assert_error(check_in(client, tok, oid, ps, body={"code": 5}), 404, "not_found")

    # Visible but not allowed: 403.
    for name in ("free", "mem_tor", "multi", "lead_sports", "lead_tor"):
        assert_error(cancel_event(client, t.tok(name), oid, ps), 403, "forbidden")
    for name in ("free", "mem_tor", "multi"):
        assert_error(post_refund(client, t.tok(name), oid, sid, s_paid["tickets"][:1]), 403, "forbidden")
        assert_error(_raw_refund(client, t.tok(name), oid, sid), 403, "forbidden")
    mm = t.tok("mem_music")
    assert_error(post_refund(client, mm, oid, m_paid["order"]["id"], m_paid["tickets"][:1]), 403, "forbidden")
    assert_error(cancel_event(client, mm, oid, p_music["id"]), 403, "forbidden")

    assert snapshot() == before

    # Visible and allowed: check-in for any staff who sees the event.
    r = check_in(client, t.tok("mem_tor"), oid, ps, code)
    assert r.status_code == 200 and r.json()["ticket"]["status"] == "checked_in", r.text
    r = check_in(client, t.tok("lead_sports"), oid, ps, s_paid["tickets"][1]["code"])
    assert r.status_code == 200, r.text
    r = check_in(client, mm, oid, p_music["id"], m_paid["tickets"][0]["code"])
    assert r.status_code == 200, r.text
    # A code of a visible event submitted at a visible but different event: 404.
    assert_error(check_in(client, mm, oid, p_music["id"], s_paid["tickets"][2]["code"]), 404, "not_found")

    # The waitlist is not an org route: teams don't affect it (rule 9).
    assert join(client, mm, ps, ps_one["id"]) == 1
    assert client.get(f"/api/events/{ps}").status_code == 200
    assert client.get(_ev(oid, ps), headers=auth(o_tok)).json()["event"]["status"] == "published"


# --------------------------------------------------------------------------
# TA23
# --------------------------------------------------------------------------

def test_org_orders_strict_buyer_me(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    p_sports, (s_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 800, "quantity": 20}],
                                   title="Sports", team_id=t.sports["id"])
    p_music, (m_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 800, "quantity": 20}],
                                  title="Music", team_id=t.music["id"])
    p_none, (n_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 0, "quantity": 20}], title="Open")
    mm_user, mm = t.mem_music
    _, other = register_user(client)

    own_s = create_order(client, mm, p_sports["id"], lines((s_tt, 2)))["order"]
    own_m = paid_order(client, mm, p_music["id"], lines((m_tt, 1)))["order"]
    other_s = create_order(client, other, p_sports["id"], lines((s_tt, 1)))["order"]
    other_m = create_order(client, other, p_music["id"], lines((m_tt, 1)))["order"]
    own_n = create_order(client, mm, p_none["id"], lines((n_tt, 1)))["order"]
    everything = [own_s["id"], own_m["id"], other_s["id"], other_m["id"], own_n["id"]]

    # The org list hides the Sports orders from mem_music, its own included.
    assert org_order_ids(client, mm, oid) == [own_m["id"], other_m["id"], own_n["id"]]
    # As a buyer it still sees and acts on its own Sports order.
    assert [o["id"] for o in list_me_orders(client, mm)] == [own_s["id"], own_m["id"], own_n["id"]]
    r = get_order(client, mm, own_s["id"])
    assert r.status_code == 200 and r.json()["order"]["id"] == own_s["id"], r.text
    r = pay_order(client, mm, own_s["id"])
    assert r.status_code == 200, r.text
    tickets = r.json()["tickets"]
    assert len(tickets) == 2 and all(x["holder_email"] == mm_user["email"] for x in tickets)
    my_tickets = [x["id"] for x in list_me_tickets(client, mm)]
    assert set(x["id"] for x in tickets) <= set(my_tickets)
    # Paid, it is still filtered out of the org list.
    assert org_order_ids(client, mm, oid) == [own_m["id"], other_m["id"], own_n["id"]]
    # Someone else's Sports order is 404 to mem_music.
    assert_error(get_order(client, mm, other_s["id"]), 404, "not_found")

    # Others' views: free staff and the owner see everything; mem_jazz sees only the no-team order.
    assert org_order_ids(client, t.tok("free"), oid) == everything
    assert org_order_ids(client, o_tok, oid) == everything
    assert org_order_ids(client, t.tok("lead_sports"), oid) == [own_s["id"], other_s["id"], own_n["id"]]
    assert org_order_ids(client, t.tok("mem_jazz"), oid) == [own_n["id"]]


# --------------------------------------------------------------------------
# TA24
# --------------------------------------------------------------------------

def test_event_team_id_empty_404(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    e_music = create_event(client, o_tok, oid, title="Music", team_id=t.music["id"])
    e_none = create_event(client, o_tok, oid, title="Open")
    before_ids = org_event_ids(client, o_tok, oid)
    snap = {e: client.get(_ev(oid, e), headers=auth(o_tok)).json() for e in before_ids}
    toks = [o_tok, t.tok("free"), t.tok("lead_music"), t.tok("mem_music"), t.tok("lead_tor")]

    for tok in toks:
        body = {**DEFAULT_EVENT, **FUTURE_EVENT, "team_id": ""}
        assert_error(client.post(f"/api/orgs/{oid}/events", json=body, headers=auth(tok)), 404, "not_found")
        for patch in ({"team_id": ""}, {"team_id": "", "title": "Renamed"}):
            assert_error(client.patch(_ev(oid, e_music["id"]), json=patch, headers=auth(tok)), 404, "not_found")
            assert_error(client.patch(_ev(oid, e_none["id"]), json=patch, headers=auth(tok)), 404, "not_found")

    # Nothing was created or changed; null still means "no team".
    assert org_event_ids(client, o_tok, oid) == before_ids
    assert {e: client.get(_ev(oid, e), headers=auth(o_tok)).json() for e in before_ids} == snap
    r = client.patch(_ev(oid, e_music["id"]), json={"team_id": None}, headers=auth(o_tok))
    assert r.status_code == 200 and r.json()["event"]["team_id"] is None, r.text
    r = client.post(f"/api/orgs/{oid}/events", json={**DEFAULT_EVENT, **FUTURE_EVENT, "team_id": None},
                    headers=auth(t.tok("mem_music")))
    assert r.status_code == 201 and r.json()["event"]["team_id"] is None, r.text


# --------------------------------------------------------------------------
# TA25
# --------------------------------------------------------------------------

def test_event_body_400_before_team_403(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    e_music = create_event(client, o_tok, oid, title="Music", team_id=t.music["id"])
    before_ids = org_event_ids(client, o_tok, oid)
    before = client.get(_ev(oid, e_music["id"]), headers=auth(o_tok)).json()
    base = {**DEFAULT_EVENT, **FUTURE_EVENT}
    # A body that can't be evaluated (wrong types, unknown or missing fields, length bounds): 400 first.
    breakers = [
        {"title": ""},
        {"bogus": 1},
        {"title": 5},
    ]
    # Field semantics (zone, time format, DST gap, ends after starts) come after the team 404 and 403
    # (SPEC 404 > 403 > 400; DECISIONS 86).
    semantic = [
        {"timezone": "Nowhere/Land"},
        {"starts_at_local": "not-a-time"},
        {"ends_at_local": "2030-06-01T18:00"},     # before the start
    ]
    create_url = f"/api/orgs/{oid}/events"

    # Create with a team the caller may not use: 403, or 400 when the body shape is invalid.
    for name, team in (("mem_music", t.sports), ("lead_music", t.tor), ("mem_jazz", t.music),
                       ("lead_sports", t.ottawa)):
        tok = t.tok(name)
        assert_error(client.post(create_url, json={**base, "team_id": team["id"]}, headers=auth(tok)),
                     403, "forbidden")
        for br in breakers:
            r = client.post(create_url, json={**base, "team_id": team["id"], **br}, headers=auth(tok))
            assert_error(r, 400, "validation_error")
        for br in semantic:
            r = client.post(create_url, json={**base, "team_id": team["id"], **br}, headers=auth(tok))
            assert_error(r, 403, "forbidden")
        missing = {k: v for k, v in base.items() if k != "title"}
        assert_error(client.post(create_url, json={**missing, "team_id": team["id"]}, headers=auth(tok)),
                     400, "validation_error")
        # An unknown team or another org's team: 404, before any semantic 400; a bad shape is still 400.
        for bad_team in (random_id(), t.b_team["id"]):
            assert_error(client.post(create_url, json={**base, "team_id": bad_team}, headers=auth(tok)),
                         404, "not_found")
            for br in semantic:
                assert_error(client.post(create_url, json={**base, "team_id": bad_team, **br},
                                         headers=auth(tok)), 404, "not_found")
            assert_error(client.post(create_url, json={**base, "team_id": bad_team, "title": ""},
                                     headers=auth(tok)), 400, "validation_error")

    # PATCH that moves an event the caller can see but may not move: 403, or 400 with a bad field.
    url = _ev(oid, e_music["id"])
    moves = [
        ("mem_music", t.jazz["id"]),       # members can't move
        ("lead_music", t.sports["id"]),    # doesn't lead the new team
        ("lead_music", None),              # leads can't move to no team
        ("free", t.jazz["id"]),            # staff in no team can't move
        ("mem_tor", t.sports["id"]),
    ]
    patch_breakers = [{"title": ""}, {"bogus": 1}, {"description": 5}, {"title": None}]
    patch_semantic = [{"timezone": "Nowhere/Land"}, {"starts_at_local": "not-a-time"},
                      {"ends_at_local": "2000-01-01T10:00"}]
    for name, team_id in moves:
        tok = t.tok(name)
        assert_error(client.patch(url, json={"team_id": team_id}, headers=auth(tok)), 403, "forbidden")
        for br in patch_breakers:
            assert_error(client.patch(url, json={"team_id": team_id, **br}, headers=auth(tok)),
                         400, "validation_error")
        for br in patch_semantic:
            assert_error(client.patch(url, json={"team_id": team_id, **br}, headers=auth(tok)),
                         403, "forbidden")
            assert_error(client.patch(url, json={"team_id": random_id(), **br}, headers=auth(tok)),
                         404, "not_found")
        assert_error(client.patch(url, json={"team_id": random_id(), "title": ""}, headers=auth(tok)),
                     400, "validation_error")
    # Path visibility still comes first: mem_jazz can't see the Music event.
    for br in patch_breakers:
        assert_error(client.patch(url, json={"team_id": t.jazz["id"], **br}, headers=auth(t.tok("mem_jazz"))),
                     404, "not_found")
    assert_error(client.patch(url, json={"team_id": t.jazz["id"]}, headers=auth(t.tok("lead_sports"))),
                 404, "not_found")

    # Nothing changed.
    assert org_event_ids(client, o_tok, oid) == before_ids
    assert client.get(url, headers=auth(o_tok)).json() == before
