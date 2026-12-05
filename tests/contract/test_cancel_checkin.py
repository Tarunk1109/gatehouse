"""Event cancellation and check-in contract: E9, E17, E18, E19, C1, C2, C3.

Note (E9): on a cancelled event, body validation (400) still comes before
event_cancelled (409) (DECISIONS 30), and staff cancelling get 403 before 409.
Publishing a cancelled draft with no ticket types is event_cancelled, not
no_ticket_types (PLAN 5.7 puts event_cancelled first among 409s).
Note (E18): after cancellation every ticket is void and nothing is held, so
`remaining` equals `quantity` by the spec's definition (DECISIONS 82: counters drop
to zero). The waitlist being cleared is checked in the DB (waitlist_entries),
since /waitlist/me is 404 for any non-published event (DECISIONS 80).
Free orders of a cancelled event become `refunded` with no ledger entry; expired
and cancelled orders are untouched (DECISIONS 82).
Note (E17): any request body on cancel is ignored (DECISIONS 82).
Note (E19): there is no DELETE route; DELETE on an event is 404 not_found
(DECISIONS 2: unknown method is 404).
Note (C3): check-in on a cancelled event gives ticket_void (all tickets are void),
not event_cancelled (DECISIONS 83). The code must be 1-200 characters.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

from conftest import (
    DEFAULT_TICKET_TYPE,
    PAST_EVENT,
    assert_error,
    assert_event_shape,
    assert_json,
    assert_no_5xx,
    assert_ticket_shape,
    assert_ts,
    auth,
    backdate_order,
    cancel_event,
    cancel_order,
    check_in,
    create_event,
    create_order,
    create_ticket_type,
    fire_parallel,
    get_order,
    join,
    ledger_all,
    ledger_rows,
    lines,
    list_me_orders,
    list_me_tickets,
    member_remaining,
    new_member,
    owner_with_org,
    paid_order,
    poll_until,
    post_order,
    random_id,
    reconcile_rows,
    refund_tickets,
    register_many,
    register_user,
    sale_event,
    waitlist_count,
)

BAD_JSON = b'{"code": nope'


def _ev(org_id, event_id, suffix=""):
    return f"/api/orgs/{org_id}/events/{event_id}{suffix}"


def _detail(client, tok, oid, eid):
    r = client.get(_ev(oid, eid), headers=auth(tok))
    assert r.status_code == 200, r.text
    return r.json()


def _order(client, tok, order_id):
    r = get_order(client, tok, order_id)
    assert r.status_code == 200, r.text
    return r.json()


def _assert_cancelled_response(r, oid):
    assert r.status_code == 200, r.text
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == {"event"}, body
    assert_event_shape(body["event"], org_id=oid, status="cancelled")
    return body["event"]


def _now():
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------
# E9
# --------------------------------------------------------------------------

def test_cancelled_event_locked(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, o_tok, oid, "staff")
    ev, (tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1000, "quantity": 10}])
    eid = ev["id"]
    cancelled = _assert_cancelled_response(cancel_event(client, o_tok, oid, eid), oid)
    assert cancelled["id"] == eid and cancelled["title"] == ev["title"]
    after_cancel = _detail(client, o_tok, oid, eid)
    assert after_cancel["event"] == cancelled

    tt_url = _ev(oid, eid, f"/ticket-types/{tt['id']}")
    for tok in (o_tok, s_tok):
        # 409 event_cancelled on every change.
        for body in ({"title": "Revived"}, {"description": "x"}, {"timezone": "UTC"}):
            assert_error(client.patch(_ev(oid, eid), json=body, headers=auth(tok)), 409, "event_cancelled")
        assert_error(client.post(_ev(oid, eid, "/publish"), headers=auth(tok)), 409, "event_cancelled")
        assert_error(client.post(_ev(oid, eid, "/ticket-types"), json=DEFAULT_TICKET_TYPE, headers=auth(tok)),
                     409, "event_cancelled")
        for body in ({"quantity": 20}, {"price_cents": 1}, {"name": "Renamed"}):
            assert_error(client.patch(tt_url, json=body, headers=auth(tok)), 409, "event_cancelled")
        # 400 still comes first.
        assert_error(client.patch(_ev(oid, eid), json={"title": ""}, headers=auth(tok)), 400, "validation_error")
        assert_error(client.post(_ev(oid, eid, "/ticket-types"), json={}, headers=auth(tok)), 400, "validation_error")
        assert_error(client.patch(tt_url, json={"price_cents": -1}, headers=auth(tok)), 400, "validation_error")
    # Cancelling again: owner 409, staff 403 (role before state).
    assert_error(cancel_event(client, o_tok, oid, eid), 409, "event_cancelled")
    assert_error(cancel_event(client, s_tok, oid, eid), 403, "forbidden")

    # Nothing changed; members still see it, the public and buyers don't.
    assert _detail(client, o_tok, oid, eid) == after_cancel
    assert _detail(client, s_tok, oid, eid)["event"]["status"] == "cancelled"
    listed = client.get(f"/api/orgs/{oid}/events", headers=auth(s_tok)).json()["items"]
    assert [(e["id"], e["status"]) for e in listed] == [(eid, "cancelled")]
    assert_error(client.get(f"/api/events/{eid}"), 404, "not_found")
    assert client.get("/api/events", params={"org": org["slug"]}).json()["items"] == []
    _, b_tok = register_user(client)
    assert_error(post_order(client, b_tok, eid, lines((tt, 1))), 404, "not_found")

    # A cancelled draft (no ticket types) is locked the same way.
    draft = create_event(client, o_tok, oid, title="Draft")
    _assert_cancelled_response(cancel_event(client, o_tok, oid, draft["id"]), oid)
    assert_error(client.patch(_ev(oid, draft["id"]), json={"title": "x"}, headers=auth(o_tok)), 409, "event_cancelled")
    assert_error(client.post(_ev(oid, draft["id"], "/publish"), headers=auth(o_tok)), 409, "event_cancelled")
    assert_error(client.post(_ev(oid, draft["id"], "/ticket-types"), json=DEFAULT_TICKET_TYPE, headers=auth(s_tok)),
                 409, "event_cancelled")
    assert_error(cancel_event(client, o_tok, oid, draft["id"]), 409, "event_cancelled")
    assert _detail(client, o_tok, oid, draft["id"])["ticket_types"] == []


# --------------------------------------------------------------------------
# E17
# --------------------------------------------------------------------------

def test_cancel_owner_only(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, o_tok, oid, "staff")
    ev, (tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1000, "quantity": 10}])
    eid = ev["id"]
    _, b_tok = register_user(client)
    paid_order(client, b_tok, eid, lines((tt, 1)))
    _, x_tok, _ = owner_with_org(client)
    before = _detail(client, o_tok, oid, eid)

    for tok in (None, "not-a-real-token"):
        assert_error(cancel_event(client, tok, oid, eid), 401, "unauthenticated")
    assert_error(cancel_event(client, s_tok, oid, eid), 403, "forbidden")
    for tok in (b_tok, x_tok):
        assert_error(cancel_event(client, tok, oid, eid), 404, "not_found")
    # 404 before 403: staff on an unknown or malformed event.
    for bad in (random_id(), "not-an-id"):
        assert_error(cancel_event(client, s_tok, oid, bad), 404, "not_found")
        assert_error(cancel_event(client, o_tok, oid, bad), 404, "not_found")

    assert _detail(client, o_tok, oid, eid) == before
    assert client.get(f"/api/events/{eid}").status_code == 200

    ev_out = _assert_cancelled_response(cancel_event(client, o_tok, oid, eid), oid)
    assert ev_out["id"] == eid
    # A second owner can cancel too; a request body is ignored.
    _, o2_tok = new_member(client, o_tok, oid, "owner")
    ev2, _ = sale_event(client, o_tok, oid)
    r = client.post(_ev(oid, ev2["id"], "/cancel"), json={"reason": "weather"}, headers=auth(o2_tok))
    _assert_cancelled_response(r, oid)
    # A staff member promoted to owner can cancel; demoted back, they can't.
    ev3, _ = sale_event(client, o_tok, oid)
    ev4, _ = sale_event(client, o_tok, oid)
    staff_id = client.get("/api/me", headers=auth(s_tok)).json()["user"]["id"]
    assert client.patch(f"/api/orgs/{oid}/members/{staff_id}", json={"role": "owner"},
                        headers=auth(o_tok)).status_code == 200
    _assert_cancelled_response(cancel_event(client, s_tok, oid, ev3["id"]), oid)
    assert client.patch(f"/api/orgs/{oid}/members/{staff_id}", json={"role": "staff"},
                        headers=auth(o_tok)).status_code == 200
    assert_error(cancel_event(client, s_tok, oid, ev4["id"]), 403, "forbidden")
    assert _detail(client, o_tok, oid, ev4["id"])["event"]["status"] == "published"


# --------------------------------------------------------------------------
# E18
# --------------------------------------------------------------------------

def test_cancel_cascade(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, o_tok, oid, "staff")
    ev, (A, B, F, S) = sale_event(client, o_tok, oid, [
        {"name": "A", "price_cents": 2000, "quantity": 20},
        {"name": "B", "price_cents": 500, "quantity": 20},
        {"name": "Free", "price_cents": 0, "quantity": 10},
        {"name": "Scarce", "price_cents": 300, "quantity": 1},
    ])
    eid = ev["id"]
    sib_ev, (sib_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1000, "quantity": 10}])
    users = register_many(7)
    (b1, t1), (b2, t2), (b3, t3), (b4, t4), (b5, t5), (w1, w1_tok), (w2, w2_tok) = users

    o1 = paid_order(client, t1, eid, lines((A, 2), (B, 1)))                     # 4500, one A checked in
    a_ticket = next(x for x in o1["tickets"] if x["ticket_type_id"] == A["id"])
    r = check_in(client, s_tok, oid, eid, a_ticket["code"])
    assert r.status_code == 200, r.text
    o2 = paid_order(client, t2, eid, lines((A, 2)))                             # 4000, then partial refund
    refund_tickets(client, o_tok, oid, o2["order"]["id"], o2["tickets"][:1])
    o3 = create_order(client, t3, eid, lines((B, 1)))["order"]                  # pending
    o4 = create_order(client, t1, eid, lines((F, 2)))                           # free, paid
    o5 = create_order(client, t2, eid, lines((B, 1)))["order"]                  # cancelled
    assert cancel_order(client, t2, o5["id"]).status_code == 200
    o6 = create_order(client, t3, eid, lines((A, 1)))["order"]                  # expired
    backdate_order(o6["id"])
    poll_until(lambda: (lambda st: (st == "expired", st))(_order(client, t3, o6["id"])["order"]["status"]))
    o7 = paid_order(client, t4, eid, lines((B, 2)))                             # fully refunded before
    refund_tickets(client, o_tok, oid, o7["order"]["id"], o7["tickets"])
    o8 = paid_order(client, t5, eid, lines((S, 1)))                             # 300, sells S out
    assert join(client, w1_tok, eid, S["id"]) == 1
    assert join(client, w2_tok, eid, S["id"]) == 2
    sib = paid_order(client, t1, sib_ev["id"], lines((sib_tt, 1)))              # another event: untouched

    entries_before, summary_before = ledger_all(client, o_tok, oid)
    assert summary_before == {"gross_cents": 4500 + 4000 + 1000 + 300 + 1000, "refunded_cents": 3000,
                              "net_cents": 10800 - 3000, "fees_cents": 0, "tax_cents": 0}

    ev_out = _assert_cancelled_response(cancel_event(client, o_tok, oid, eid), oid)
    assert ev_out["id"] == eid

    # Orders.
    want_status = {
        o1["order"]["id"]: (t1, "refunded"), o2["order"]["id"]: (t2, "refunded"),
        o3["id"]: (t3, "cancelled"), o4["order"]["id"]: (t1, "refunded"),
        o5["id"]: (t2, "cancelled"), o6["id"]: (t3, "expired"),
        o7["order"]["id"]: (t4, "refunded"), o8["order"]["id"]: (t5, "refunded"),
        sib["order"]["id"]: (t1, "paid"),
    }
    finals = {}
    for order_id, (tok, status) in want_status.items():
        g = _order(client, tok, order_id)
        assert g["order"]["status"] == status, (order_id, g["order"])
        finals[order_id] = g
    for order_id in (o1["order"]["id"], o2["order"]["id"], o4["order"]["id"], o7["order"]["id"],
                     o8["order"]["id"]):
        assert finals[order_id]["tickets"], order_id
        assert {x["status"] for x in finals[order_id]["tickets"]} == {"void"}, finals[order_id]
    for order_id in (o3["id"], o5["id"], o6["id"]):
        assert finals[order_id]["tickets"] == []
    assert [x["status"] for x in finals[sib["order"]["id"]]["tickets"]] == ["valid"]
    org_orders = {o["id"]: o["status"] for o in
                  client.get(f"/api/orgs/{oid}/orders", params={"limit": 100}, headers=auth(o_tok)).json()["items"]}
    assert org_orders == {k: v[1] for k, v in want_status.items()}

    # Ledger: append-only, one refund entry per order with something paid left to refund.
    entries_after, summary_after = ledger_all(client, o_tok, oid)
    assert entries_after[:len(entries_before)] == entries_before
    new = entries_after[len(entries_before):]
    assert all(e["type"] == "refund" and e["event_id"] == eid for e in new), new
    assert len({e["refund_id"] for e in new}) == len(new)
    assert sorted((e["order_id"], e["amount_cents"]) for e in new) == sorted([
        (o1["order"]["id"], 4500), (o2["order"]["id"], 2000), (o8["order"]["id"], 300)])
    assert summary_after == {"gross_cents": summary_before["gross_cents"],
                             "refunded_cents": summary_before["refunded_cents"] + 6800,
                             "net_cents": summary_before["net_cents"] - 6800,
                             "fees_cents": 0, "tax_cents": 0}
    assert ledger_rows(o1["order"]["id"]) == [("payment", 4500), ("refund", 4500)]
    assert ledger_rows(o2["order"]["id"]) == [("payment", 4000), ("refund", 2000), ("refund", 2000)]
    assert ledger_rows(o4["order"]["id"]) == []
    assert ledger_rows(o7["order"]["id"]) == [("payment", 1000), ("refund", 1000)]
    assert ledger_rows(o8["order"]["id"]) == [("payment", 300), ("refund", 300)]
    assert ledger_rows(o3["id"]) == [] and ledger_rows(o6["id"]) == []
    # The invariant: gross = totals of orders ever paid, refunded = prices of voided tickets.
    paid_totals = sum(g["order"]["total_cents"] for g in finals.values() if g["order"]["paid_at"] is not None)
    void_prices = sum(x["price_cents"] for g in finals.values() for x in g["tickets"] if x["status"] == "void")
    assert summary_after["gross_cents"] == paid_totals == 10800
    assert summary_after["refunded_cents"] == void_prices == 9800

    # Waitlist cleared, nobody promoted.
    assert waitlist_count(S["id"]) == 0
    assert list_me_orders(client, w1_tok) == [] and list_me_orders(client, w2_tok) == []

    # Nothing sold or held any more.
    assert member_remaining(client, o_tok, oid, eid) == {A["id"]: 20, B["id"]: 20, F["id"]: 10, S["id"]: 1}

    # Holders see void tickets; the public sees nothing; nobody can buy.
    mine = {x["id"]: x["status"] for x in list_me_tickets(client, t1)}
    for x in o1["tickets"] + o4["tickets"]:
        assert mine[x["id"]] == "void"
    assert mine[sib["tickets"][0]["id"]] == "valid"
    assert_error(client.get(f"/api/events/{eid}"), 404, "not_found")
    assert eid not in [e["id"] for e in client.get("/api/events", params={"org": org["slug"], "limit": 100})
                       .json()["items"]]
    assert_error(post_order(client, t3, eid, lines((B, 1))), 404, "not_found")
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# E19
# --------------------------------------------------------------------------

def test_cancel_any_state(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]

    # Drafts, with and without ticket types.
    bare = create_event(client, o_tok, oid, title="Bare draft")
    _assert_cancelled_response(cancel_event(client, o_tok, oid, bare["id"]), oid)
    d = create_event(client, o_tok, oid, title="Draft")
    create_ticket_type(client, o_tok, oid, d["id"])
    _assert_cancelled_response(cancel_event(client, o_tok, oid, d["id"]), oid)

    # A published event that is long over.
    past, _ = sale_event(client, o_tok, oid, **PAST_EVENT)
    _assert_cancelled_response(cancel_event(client, o_tok, oid, past["id"]), oid)

    # An event that sold tickets and then started: still cancellable, and refunds.
    live, (tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1200, "quantity": 5}])
    _, b_tok = register_user(client)
    p = paid_order(client, b_tok, live["id"], lines((tt, 2)))
    start = _now() - timedelta(hours=1)
    r = client.patch(_ev(oid, live["id"]), headers=auth(o_tok), json={
        "timezone": "UTC", "starts_at_local": start.strftime("%Y-%m-%dT%H:%M"),
        "ends_at_local": (start + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")})
    assert r.status_code == 200, r.text
    assert_error(post_order(client, b_tok, live["id"], lines((tt, 1))), 409, "sales_closed")   # started
    _assert_cancelled_response(cancel_event(client, o_tok, oid, live["id"]), oid)
    g = _order(client, b_tok, p["order"]["id"])
    assert g["order"]["status"] == "refunded"
    assert {x["status"] for x in g["tickets"]} == {"void"}
    assert ledger_rows(p["order"]["id"]) == [("payment", 2400), ("refund", 2400)]

    # There is no delete route: DELETE is 404 and the event is untouched.
    keep, _ = sale_event(client, o_tok, oid)
    before = _detail(client, o_tok, oid, keep["id"])
    for target in (keep["id"], bare["id"]):
        r = client.delete(_ev(oid, target), headers=auth(o_tok))
        assert_error(r, 404, "not_found")
    assert _detail(client, o_tok, oid, keep["id"]) == before
    assert client.get(f"/api/events/{keep['id']}").status_code == 200
    assert _detail(client, o_tok, oid, bare["id"])["event"]["status"] == "cancelled"
    ids = [e["id"] for e in client.get(f"/api/orgs/{oid}/events", headers=auth(o_tok)).json()["items"]]
    assert ids == [bare["id"], d["id"], past["id"], live["id"], keep["id"]]
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# C1
# --------------------------------------------------------------------------

def test_checkin(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, o_tok, oid, "staff")
    ev, (tt, free) = sale_event(client, o_tok, oid, [
        {"name": "Paid", "price_cents": 1000, "quantity": 10},
        {"name": "Free", "price_cents": 0, "quantity": 10},
    ])
    eid = ev["id"]
    buyer, b_tok = register_user(client)
    _, x_tok, _ = owner_with_org(client)
    p = paid_order(client, b_tok, eid, lines((tt, 2)))
    t1, t2 = p["tickets"]

    # Not allowed: no token 401, the buyer (attendee) and outsiders 404. Nothing changes.
    assert_error(check_in(client, None, oid, eid, t1["code"]), 401, "unauthenticated")
    for tok in (b_tok, x_tok):
        assert_error(check_in(client, tok, oid, eid, t1["code"]), 404, "not_found")
    assert [x["status"] for x in _order(client, b_tok, p["order"]["id"])["tickets"]] == ["valid", "valid"]

    # Staff checks in the first ticket.
    r = check_in(client, s_tok, oid, eid, t1["code"])
    assert r.status_code == 200, r.text
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == {"ticket"}, body
    ticket = body["ticket"]
    assert_ticket_shape(ticket, order_id=p["order"]["id"], holder=buyer)
    assert ticket["id"] == t1["id"] and ticket["code"] == t1["code"]
    assert ticket["status"] == "checked_in"
    at = assert_ts(ticket["checked_in_at"])
    assert abs(at - _now()) < timedelta(minutes=10), ticket
    assert at >= assert_ts(t1["created_at"])
    assert {k: v for k, v in ticket.items() if k not in ("status", "checked_in_at")} == \
        {k: v for k, v in t1.items() if k not in ("status", "checked_in_at")}

    g = _order(client, b_tok, p["order"]["id"])
    assert g["order"]["status"] == "paid"
    assert g["tickets"][0] == ticket
    assert g["tickets"][1]["status"] == "valid" and g["tickets"][1]["checked_in_at"] is None

    # The owner checks in the second; the holder sees both.
    r = check_in(client, o_tok, oid, eid, t2["code"])
    assert r.status_code == 200 and r.json()["ticket"]["status"] == "checked_in", r.text
    assert {x["id"]: x["status"] for x in list_me_tickets(client, b_tok)} == \
        {t1["id"]: "checked_in", t2["id"]: "checked_in"}
    # Free tickets check in like any other.
    f = create_order(client, b_tok, eid, lines((free, 1)))
    r = check_in(client, s_tok, oid, eid, f["tickets"][0]["code"])
    assert r.status_code == 200 and r.json()["ticket"]["id"] == f["tickets"][0]["id"], r.text
    assert_ts(r.json()["ticket"]["checked_in_at"])


# --------------------------------------------------------------------------
# C2
# --------------------------------------------------------------------------

def test_checkin_race(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, o_tok, oid, "staff")
    _, s2_tok = new_member(client, o_tok, oid, "staff")
    ev, (tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1000, "quantity": 10}])
    eid = ev["id"]
    _, b_tok = register_user(client)
    p = paid_order(client, b_tok, eid, lines((tt, 4)))
    t1, t2, t3, t4 = p["tickets"]

    # Sequential: the second check-in is 409, whoever scans.
    first = check_in(client, s_tok, oid, eid, t1["code"])
    assert first.status_code == 200, first.text
    for tok in (s_tok, s2_tok, o_tok):
        assert_error(check_in(client, tok, oid, eid, t1["code"]), 409, "already_checked_in")
    assert _order(client, b_tok, p["order"]["id"])["tickets"][0] == first.json()["ticket"]

    # 50 scanners submit the same code at once: exactly one 200.
    toks = [s_tok, s2_tok, o_tok]
    results = fire_parallel([
        (lambda c, tok=toks[i % 3]: check_in(c, tok, oid, eid, t2["code"])) for i in range(50)
    ])
    assert_no_5xx(results, "same-code check-in")
    ok = [r for r in results if r.status_code == 200]
    assert len(ok) == 1, Counter(r.status_code for r in results)
    for r in results:
        if r.status_code != 200:
            assert_error(r, 409, "already_checked_in")
    winner = ok[0].json()["ticket"]
    assert winner["id"] == t2["id"] and winner["status"] == "checked_in"
    assert _order(client, b_tok, p["order"]["id"])["tickets"][1] == winner

    # Two codes racing together, 25 scans each: one 200 per code.
    calls = [(lambda c, code=(t3 if i % 2 == 0 else t4)["code"], tok=toks[i % 3]:
              check_in(c, tok, oid, eid, code)) for i in range(50)]
    results = fire_parallel(calls)
    assert_no_5xx(results, "two-code check-in")
    by_code = Counter()
    for i, r in enumerate(results):
        if r.status_code == 200:
            by_code["t3" if i % 2 == 0 else "t4"] += 1
        else:
            assert_error(r, 409, "already_checked_in")
    assert by_code == {"t3": 1, "t4": 1}, by_code
    assert [x["status"] for x in _order(client, b_tok, p["order"]["id"])["tickets"]] == ["checked_in"] * 4


# --------------------------------------------------------------------------
# C3
# --------------------------------------------------------------------------

def test_checkin_errors(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, o_tok, oid, "staff")
    ev, (tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1000, "quantity": 10}])
    eid = ev["id"]
    other, (ot,) = sale_event(client, o_tok, oid, [{"price_cents": 500, "quantity": 10}])
    _, x_tok, org_x = owner_with_org(client)
    ev_x, (tt_x,) = sale_event(client, x_tok, org_x["id"], [{"price_cents": 500, "quantity": 10}])
    _, b_tok = register_user(client)
    p = paid_order(client, b_tok, eid, lines((tt, 4)))
    t1, t2, t3, t4 = p["tickets"]
    q = paid_order(client, b_tok, other["id"], lines((ot, 1)))
    xq = paid_order(client, b_tok, ev_x["id"], lines((tt_x, 1)))

    def statuses():
        return [x["status"] for x in _order(client, b_tok, p["order"]["id"])["tickets"]]

    # A refunded (void) ticket: ticket_void.
    refund_tickets(client, o_tok, oid, p["order"]["id"], [t1])
    for tok in (s_tok, o_tok):
        assert_error(check_in(client, tok, oid, eid, t1["code"]), 409, "ticket_void")

    # Unknown codes and tickets of other events (same org or another org): 404.
    swapped = t2["code"].swapcase()
    assert swapped != t2["code"]
    for code in ("no-such-code", "A" * 32, t2["code"][:-1], t2["code"] + "x", swapped,
                 q["tickets"][0]["code"], xq["tickets"][0]["code"]):
        assert_error(check_in(client, s_tok, oid, eid, code), 404, "not_found")
    assert_error(check_in(client, s_tok, oid, other["id"], t2["code"]), 404, "not_found")
    assert_error(check_in(client, x_tok, org_x["id"], ev_x["id"], t2["code"]), 404, "not_found")
    # Event in the wrong org path, unknown event, outsider: 404, before any body check.
    for org_id, ev_id, tok in ((oid, ev_x["id"], o_tok), (org_x["id"], eid, x_tok), (oid, random_id(), s_tok),
                               (oid, "not-an-id", s_tok), (oid, eid, x_tok)):
        assert_error(check_in(client, tok, org_id, ev_id, t2["code"]), 404, "not_found")
        assert_error(check_in(client, tok, org_id, ev_id, body={}), 404, "not_found")

    # Bad bodies: 400 validation_error.
    for body in ({}, {"code": 5}, {"code": None}, {"code": ""}, {"code": "x" * 201}, {"code": [t2["code"]]},
                 {"code": t2["code"], "extra": 1}, [t2["code"]], "just-a-string"):
        assert_error(check_in(client, s_tok, oid, eid, body=body), 400, "validation_error")
    r = client.post(_ev(oid, eid, "/check-in"), content=BAD_JSON,
                    headers={**auth(s_tok), "Content-Type": "application/json"})
    assert_error(r, 400, "validation_error")
    assert statuses() == ["void", "valid", "valid", "valid"]

    # After a cancellation every ticket is void, checked-in ones included: ticket_void.
    assert check_in(client, s_tok, oid, eid, t2["code"]).status_code == 200
    assert_error(check_in(client, s_tok, oid, eid, t2["code"]), 409, "already_checked_in")
    assert cancel_event(client, o_tok, oid, eid).status_code == 200
    for x in (t2, t3, t4, t1):
        assert_error(check_in(client, s_tok, oid, eid, x["code"]), 409, "ticket_void")
    assert statuses() == ["void"] * 4
    # The sibling event is unaffected.
    r = check_in(client, s_tok, oid, other["id"], q["tickets"][0]["code"])
    assert r.status_code == 200, r.text
    assert reconcile_rows() == []
