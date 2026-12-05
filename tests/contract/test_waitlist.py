"""Waitlist contract: W1-W6.

Note (W1): join check order is 401 > event not published 404 > ticket type not in
the event 404 > event started 409 sales_closed > already_on_waitlist >
not_sold_out (DECISIONS 79). The ticket type's own sales window is not checked,
only the event start.
Note (W2): leave and /me need a published event and a ticket type of it (404),
then membership of the list (404). Leaving after the event started is allowed
(DECISIONS 80). Leave returns 204 with an empty body.
Note (W3/W5): a promoted order is a normal 1-ticket order at the ticket type's
*current* price, `pending` with expires_at = now + ORDER_HOLD_SECONDS
(DECISIONS 81). It is found through the promoted user's GET /api/me/orders.
Note (W4): raising `quantity` also releases units to the waitlist (DECISIONS 81).
"""

from __future__ import annotations

from conftest import (
    ORDER_HOLD_SECONDS,
    PAST_EVENT,
    assert_error,
    assert_order_shape,
    assert_position,
    assert_ticket_shape,
    assert_ts,
    auth,
    backdate_order,
    cancel_event,
    cancel_order,
    create_event,
    create_order,
    create_ticket_type,
    get_order,
    join,
    join_waitlist,
    leave_waitlist,
    ledger_rows,
    lines,
    list_me_orders,
    list_me_tickets,
    member_remaining,
    new_member,
    owner_with_org,
    paid_order,
    pay_order,
    poll_until,
    post_order,
    public_remaining,
    random_id,
    reconcile_rows,
    refund_tickets,
    register_many,
    register_user,
    sale_event,
    waitlist_me,
    waitlist_position,
)


def _remaining(client, tok, oid, eid, tt_id):
    pub = public_remaining(client, eid)[tt_id]
    mem = member_remaining(client, tok, oid, eid)[tt_id]
    assert pub == mem, (pub, mem)
    return pub


def _promoted(client, user, tok, eid, tt_id, price):
    """The user's single order, asserted to be a fresh 1-ticket promotion."""
    orders = list_me_orders(client, tok)
    assert len(orders) == 1, orders
    o = orders[0]
    status = "paid" if price == 0 else "pending"
    assert_order_shape(o, status=status, event_id=eid, user_id=user["id"])
    assert o["items"] == [{"ticket_type_id": tt_id, "quantity": 1, "unit_price_cents": price}], o
    assert o["total_cents"] == price
    if price == 0:
        assert o["expires_at"] is None
        assert_ts(o["paid_at"])
    else:
        assert o["paid_at"] is None and o["card_last4"] is None
        held = (assert_ts(o["expires_at"]) - assert_ts(o["created_at"])).total_seconds()
        assert abs(held - ORDER_HOLD_SECONDS) <= 5, o
    return o


def _positions(client, users, eid, tt_id):
    return [waitlist_position(client, tok, eid, tt_id) for _, tok in users]


# --------------------------------------------------------------------------
# W1
# --------------------------------------------------------------------------

def test_waitlist_join_rules(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, o_tok, oid, "staff")
    ev, (tt, open_tt) = sale_event(client, o_tok, oid, [
        {"name": "Small", "price_cents": 1000, "quantity": 2},
        {"name": "Open", "price_cents": 1000, "quantity": 50},
    ])
    eid = ev["id"]
    other_ev, (other_tt,) = sale_event(client, o_tok, oid, [{"quantity": 1}])
    draft = create_event(client, o_tok, oid, title="Draft")
    d_tt = create_ticket_type(client, o_tok, oid, draft["id"], quantity=1)
    _, b_tok = register_user(client)
    (u1, t1), (u2, t2) = register_many(2)

    # 401 first, whatever the ids.
    for e, t in ((eid, tt["id"]), (random_id(), random_id()), ("x", "y")):
        for headers_tok in (None, "not-a-real-token"):
            assert_error(join_waitlist(client, headers_tok, e, t), 401, "unauthenticated")
            assert_error(leave_waitlist(client, headers_tok, e, t), 401, "unauthenticated")
            assert_error(waitlist_me(client, headers_tok, e, t), 401, "unauthenticated")

    # 404: unknown, malformed or draft event; ticket type of another event, unknown or malformed.
    for e, t in ((random_id(), tt["id"]), ("not-an-id", tt["id"]), (draft["id"], d_tt["id"]),
                 (eid, other_tt["id"]), (other_ev["id"], tt["id"]), (eid, random_id()), (eid, "nope"),
                 (eid, d_tt["id"])):
        assert_error(join_waitlist(client, t1, e, t), 404, "not_found")
        assert_error(leave_waitlist(client, t1, e, t), 404, "not_found")
        assert_error(waitlist_me(client, t1, e, t), 404, "not_found")

    # Units remain: not_sold_out. A held unit counts as taken, but one still remains.
    assert_error(join_waitlist(client, t1, eid, tt["id"]), 409, "not_sold_out")
    create_order(client, b_tok, eid, lines((tt, 1)))
    assert_error(join_waitlist(client, t1, eid, tt["id"]), 409, "not_sold_out")
    paid_order(client, b_tok, eid, lines((tt, 1)))
    assert _remaining(client, o_tok, oid, eid, tt["id"]) == 0

    # Sold out (one sold, one held): join is 201 {position}.
    r = join_waitlist(client, t1, eid, tt["id"])
    assert assert_position(r, 201) == 1
    assert assert_position(waitlist_me(client, t1, eid, tt["id"])) == 1
    assert_error(join_waitlist(client, t1, eid, tt["id"]), 409, "already_on_waitlist")
    assert waitlist_position(client, t1, eid, tt["id"]) == 1
    # Per ticket type: the open one is not sold out.
    assert_error(join_waitlist(client, t1, eid, open_tt["id"]), 409, "not_sold_out")
    assert waitlist_position(client, t1, eid, open_tt["id"]) is None
    # Any authenticated user may join, members included.
    assert join(client, s_tok, eid, tt["id"]) == 2
    assert join(client, o_tok, eid, tt["id"]) == 3

    # The ticket type's sales window is not checked, only the event start.
    closed = create_ticket_type(client, o_tok, oid, eid, name="Closed window", quantity=1)
    create_order(client, b_tok, eid, lines((closed, 1)))
    r = client.patch(f"/api/orgs/{oid}/events/{eid}/ticket-types/{closed['id']}",
                     json={"sales_end": "2021-01-01T00:00:00Z"}, headers=auth(o_tok))
    assert r.status_code == 200, r.text
    assert join(client, t2, eid, closed["id"]) == 1

    # A published event that already started: sales_closed, before not_sold_out.
    past, (past_tt,) = sale_event(client, o_tok, oid, [{"quantity": 5}], **PAST_EVENT)
    assert_error(join_waitlist(client, t1, past["id"], past_tt["id"]), 409, "sales_closed")
    # Our event starts (moved into the past): sales_closed beats already_on_waitlist and not_sold_out.
    r = client.patch(f"/api/orgs/{oid}/events/{eid}",
                     json={"timezone": "UTC", "starts_at_local": "2020-01-01T10:00",
                           "ends_at_local": "2020-01-01T12:00"}, headers=auth(o_tok))
    assert r.status_code == 200, r.text
    assert_error(join_waitlist(client, t1, eid, tt["id"]), 409, "sales_closed")
    assert_error(join_waitlist(client, t2, eid, tt["id"]), 409, "sales_closed")
    assert_error(join_waitlist(client, t2, eid, open_tt["id"]), 409, "sales_closed")
    # Leaving after the start is allowed, and the others move up.
    r = leave_waitlist(client, s_tok, eid, tt["id"])
    assert r.status_code == 204 and r.content == b"", r.text
    assert waitlist_position(client, t1, eid, tt["id"]) == 1
    assert waitlist_position(client, o_tok, eid, tt["id"]) == 2

    # A cancelled event: 404 on all three routes.
    assert cancel_event(client, o_tok, oid, eid).status_code == 200
    for tok in (t1, o_tok, t2):
        assert_error(join_waitlist(client, tok, eid, tt["id"]), 404, "not_found")
        assert_error(leave_waitlist(client, tok, eid, tt["id"]), 404, "not_found")
        assert_error(waitlist_me(client, tok, eid, tt["id"]), 404, "not_found")


# --------------------------------------------------------------------------
# W2
# --------------------------------------------------------------------------

def test_waitlist_positions(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    ev, (tt, tt2) = sale_event(client, o_tok, oid, [
        {"name": "One", "price_cents": 500, "quantity": 1},
        {"name": "Two", "price_cents": 500, "quantity": 1},
    ])
    eid, tid = ev["id"], tt["id"]
    other_ev, (other_tt,) = sale_event(client, o_tok, oid, [{"quantity": 1}])
    _, b_tok = register_user(client)
    paid_order(client, b_tok, eid, lines((tt, 1)))
    paid_order(client, b_tok, eid, lines((tt2, 1)))
    users = register_many(6)
    u = users[:5]
    stranger = users[5]

    # First come, first served.
    assert [join(client, tok, eid, tid) for _, tok in u] == [1, 2, 3, 4, 5]
    assert _positions(client, u, eid, tid) == [1, 2, 3, 4, 5]

    # Leaving moves everyone behind up.
    r = leave_waitlist(client, u[2][1], eid, tid)
    assert r.status_code == 204 and r.content == b"", r.text
    assert _positions(client, u, eid, tid) == [1, 2, None, 3, 4]
    assert_error(leave_waitlist(client, u[2][1], eid, tid), 404, "not_found")
    assert_error(waitlist_me(client, u[2][1], eid, tid), 404, "not_found")
    # Someone who never joined: 404 on leave and /me.
    assert_error(leave_waitlist(client, stranger[1], eid, tid), 404, "not_found")
    assert_error(waitlist_me(client, stranger[1], eid, tid), 404, "not_found")

    # Rejoining goes to the back.
    assert join(client, u[2][1], eid, tid) == 5
    assert _positions(client, u, eid, tid) == [1, 2, 5, 3, 4]
    # The head leaves.
    assert leave_waitlist(client, u[0][1], eid, tid).status_code == 204
    assert _positions(client, u, eid, tid) == [None, 1, 4, 2, 3]

    # Lists are per ticket type.
    assert join(client, u[4][1], eid, tt2["id"]) == 1
    assert join(client, u[0][1], eid, tt2["id"]) == 2
    assert _positions(client, u, eid, tid) == [None, 1, 4, 2, 3]
    assert leave_waitlist(client, u[4][1], eid, tt2["id"]).status_code == 204
    assert waitlist_position(client, u[0][1], eid, tt2["id"]) == 1
    assert _positions(client, u, eid, tid) == [None, 1, 4, 2, 3]

    # Leave and /me with a ticket type of another event, or an unknown event: 404.
    for e, t in ((eid, other_tt["id"]), (other_ev["id"], tid), (random_id(), tid), (eid, random_id())):
        assert_error(leave_waitlist(client, u[1][1], e, t), 404, "not_found")
        assert_error(waitlist_me(client, u[1][1], e, t), 404, "not_found")
    assert _positions(client, u, eid, tid) == [None, 1, 4, 2, 3]


# --------------------------------------------------------------------------
# W3
# --------------------------------------------------------------------------

def test_waitlist_promote(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    ev, (tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1500, "quantity": 3}])
    eid, tid = ev["id"], tt["id"]
    (_, a_tok), (b_user, b_tok), (_, c_tok) = register_many(3)
    a = create_order(client, a_tok, eid, lines((tt, 1)))["order"]
    b = paid_order(client, b_tok, eid, lines((tt, 1)))
    c = create_order(client, c_tok, eid, lines((tt, 1)))["order"]
    w = register_many(4)
    assert [join(client, tok, eid, tid) for _, tok in w] == [1, 2, 3, 4]

    # 1. Release by cancel: the first in line gets a pending 1-ticket order.
    assert cancel_order(client, a_tok, a["id"]).status_code == 200
    p1 = _promoted(client, w[0][0], w[0][1], eid, tid, 1500)
    g = get_order(client, w[0][1], p1["id"])
    assert g.status_code == 200 and g.json() == {"order": p1, "tickets": []}, g.text
    assert _positions(client, w, eid, tid) == [None, 1, 2, 3]
    assert _remaining(client, o_tok, oid, eid, tid) == 0
    org_orders = client.get(f"/api/orgs/{oid}/orders", params={"limit": 100}, headers=auth(o_tok)).json()["items"]
    assert p1["id"] in [o["id"] for o in org_orders]
    # The promoted order is a normal order: the user pays it.
    r = pay_order(client, w[0][1], p1["id"])
    assert r.status_code == 200, r.text
    assert r.json()["order"]["status"] == "paid" and len(r.json()["tickets"]) == 1
    assert_ticket_shape(r.json()["tickets"][0], order_id=p1["id"], holder=w[0][0])
    assert ledger_rows(p1["id"]) == [("payment", 1500)]

    # 2. Release by refund.
    body = refund_tickets(client, o_tok, oid, b["order"]["id"], b["tickets"])
    assert body["order"]["status"] == "refunded"
    _promoted(client, w[1][0], w[1][1], eid, tid, 1500)
    assert _positions(client, w, eid, tid) == [None, None, 1, 2]
    assert _remaining(client, o_tok, oid, eid, tid) == 0
    assert [o["status"] for o in list_me_orders(client, b_tok)] == ["refunded"]

    # 3. Release by expiry, at the current price.
    r = client.patch(f"/api/orgs/{oid}/events/{eid}/ticket-types/{tid}", json={"price_cents": 2000},
                     headers=auth(o_tok))
    assert r.status_code == 200, r.text
    backdate_order(c["id"])
    poll_until(lambda: (lambda os: (len(os) == 1, os))(list_me_orders(client, w[2][1])), timeout=15)
    _promoted(client, w[2][0], w[2][1], eid, tid, 2000)
    assert get_order(client, c_tok, c["id"]).json()["order"]["status"] == "expired"
    assert _positions(client, w, eid, tid) == [None, None, None, 1]
    assert list_me_orders(client, w[3][1]) == []
    assert _remaining(client, o_tok, oid, eid, tid) == 0
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# W4
# --------------------------------------------------------------------------

def test_waitlist_promote_free(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    ev, (tt,) = sale_event(client, o_tok, oid, [{"name": "Free", "price_cents": 0, "quantity": 1}])
    eid, tid = ev["id"], tt["id"]
    _, a_tok = register_user(client)
    a = create_order(client, a_tok, eid, lines((tt, 1)))
    assert a["order"]["status"] == "paid"
    w = register_many(3)
    assert join(client, w[0][1], eid, tid) == 1
    assert join(client, w[1][1], eid, tid) == 2

    # A refund releases the unit; the free promotion is paid with its ticket issued.
    fr = refund_tickets(client, o_tok, oid, a["order"]["id"], a["tickets"])
    assert fr["refund"]["amount_cents"] == 0
    p = _promoted(client, w[0][0], w[0][1], eid, tid, 0)
    g = get_order(client, w[0][1], p["id"]).json()
    assert g["order"] == p and len(g["tickets"]) == 1
    ticket = g["tickets"][0]
    assert_ticket_shape(ticket, order_id=p["id"], holder=w[0][0])
    assert ticket["status"] == "valid" and ticket["price_cents"] == 0 and ticket["ticket_type_id"] == tid
    assert [t["id"] for t in list_me_tickets(client, w[0][1])] == [ticket["id"]]
    assert ledger_rows(p["id"]) == []                     # free: no payment entry
    assert_error(pay_order(client, w[0][1], p["id"]), 409, "invalid_order_state")
    assert _positions(client, w[:2], eid, tid) == [None, 1]
    assert _remaining(client, o_tok, oid, eid, tid) == 0

    # Raising quantity releases a unit too: the next person gets it.
    r = client.patch(f"/api/orgs/{oid}/events/{eid}/ticket-types/{tid}", json={"quantity": 2},
                     headers=auth(o_tok))
    assert r.status_code == 200, r.text
    assert r.json()["ticket_type"]["remaining"] == 0
    _promoted(client, w[1][0], w[1][1], eid, tid, 0)
    assert _positions(client, w[:2], eid, tid) == [None, None]
    # Empty list: a further increase goes to public sale.
    r = client.patch(f"/api/orgs/{oid}/events/{eid}/ticket-types/{tid}", json={"quantity": 3},
                     headers=auth(o_tok))
    assert r.status_code == 200 and r.json()["ticket_type"]["remaining"] == 1, r.text
    assert list_me_orders(client, w[2][1]) == []
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# W5
# --------------------------------------------------------------------------

def test_waitlist_chain(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    ev, (tt, tt2) = sale_event(client, o_tok, oid, [
        {"name": "Pair", "price_cents": 1000, "quantity": 2},
        {"name": "Trio", "price_cents": 300, "quantity": 3},
    ])
    eid, tid = ev["id"], tt["id"]
    _, a_tok = register_user(client)
    a = create_order(client, a_tok, eid, lines((tt, 2)))["order"]
    w = register_many(5)
    assert [join(client, tok, eid, tid) for _, tok in w[:4]] == [1, 2, 3, 4]

    # Two units released at once: two people promoted, one unit each.
    assert cancel_order(client, a_tok, a["id"]).status_code == 200
    p1 = _promoted(client, w[0][0], w[0][1], eid, tid, 1000)
    p2 = _promoted(client, w[1][0], w[1][1], eid, tid, 1000)
    assert _positions(client, w[:4], eid, tid) == [None, None, 1, 2]
    assert _remaining(client, o_tok, oid, eid, tid) == 0

    # A cancelled promotion passes to the next person.
    r = cancel_order(client, w[0][1], p1["id"])
    assert r.status_code == 200 and r.json()["order"]["status"] == "cancelled", r.text
    p3 = _promoted(client, w[2][0], w[2][1], eid, tid, 1000)
    assert _positions(client, w[:4], eid, tid) == [None, None, None, 1]
    assert _remaining(client, o_tok, oid, eid, tid) == 0

    # An expired promotion passes on too.
    backdate_order(p2["id"])
    poll_until(lambda: (lambda os: (len(os) == 1, os))(list_me_orders(client, w[3][1])), timeout=15)
    p4 = _promoted(client, w[3][0], w[3][1], eid, tid, 1000)
    assert get_order(client, w[1][1], p2["id"]).json()["order"]["status"] == "expired"
    assert _positions(client, w[:4], eid, tid) == [None, None, None, None]
    assert _remaining(client, o_tok, oid, eid, tid) == 0

    # Nobody was promoted twice.
    assert [[o["status"] for o in list_me_orders(client, tok)] for _, tok in w[:4]] == \
        [["cancelled"], ["expired"], ["pending"], ["pending"]]

    # With the list empty, released units go back on public sale.
    assert cancel_order(client, w[2][1], p3["id"]).status_code == 200
    assert _remaining(client, o_tok, oid, eid, tid) == 1
    _, n_tok = register_user(client)
    assert post_order(client, n_tok, eid, lines((tt, 1))).status_code == 201
    assert _remaining(client, o_tok, oid, eid, tid) == 0
    assert cancel_order(client, w[3][1], p4["id"]).status_code == 200
    assert _remaining(client, o_tok, oid, eid, tid) == 1

    # More units than people: one promotion, the rest on public sale.
    a2 = create_order(client, a_tok, eid, lines((tt2, 3)))["order"]
    assert join(client, w[4][1], eid, tt2["id"]) == 1
    assert cancel_order(client, a_tok, a2["id"]).status_code == 200
    _promoted(client, w[4][0], w[4][1], eid, tt2["id"], 300)
    assert waitlist_position(client, w[4][1], eid, tt2["id"]) is None
    assert _remaining(client, o_tok, oid, eid, tt2["id"]) == 2
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# W6
# --------------------------------------------------------------------------

def test_waitlist_no_sniping(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    ev, (tt,) = sale_event(client, o_tok, oid, [{"price_cents": 800, "quantity": 1}])
    eid, tid = ev["id"], tt["id"]
    (_, a_tok), (w1, w1_tok), (w2, w2_tok), (sn, sn_tok), (_, late_tok), (_, b_tok) = register_many(6)
    a = create_order(client, a_tok, eid, lines((tt, 1)))["order"]
    assert join(client, w1_tok, eid, tid) == 1
    assert join(client, w2_tok, eid, tid) == 2

    # Released with people waiting: nothing goes on public sale.
    assert cancel_order(client, a_tok, a["id"]).status_code == 200
    p1 = _promoted(client, w1, w1_tok, eid, tid, 800)
    assert _remaining(client, o_tok, oid, eid, tid) == 0
    assert_error(post_order(client, sn_tok, eid, lines((tt, 1))), 409, "sold_out")
    assert join(client, sn_tok, eid, tid) == 2              # the sniper can only queue

    assert cancel_order(client, w1_tok, p1["id"]).status_code == 200
    p2 = _promoted(client, w2, w2_tok, eid, tid, 800)
    assert _remaining(client, o_tok, oid, eid, tid) == 0
    assert_error(post_order(client, late_tok, eid, lines((tt, 1))), 409, "sold_out")
    assert waitlist_position(client, sn_tok, eid, tid) == 1

    assert cancel_order(client, w2_tok, p2["id"]).status_code == 200
    p3 = _promoted(client, sn, sn_tok, eid, tid, 800)
    assert _remaining(client, o_tok, oid, eid, tid) == 0
    assert_error(post_order(client, late_tok, eid, lines((tt, 1))), 409, "sold_out")

    # A refund with someone waiting: still no public sale.
    r = pay_order(client, sn_tok, p3["id"])
    assert r.status_code == 200, r.text
    assert join(client, late_tok, eid, tid) == 1
    refund_tickets(client, o_tok, oid, p3["id"], r.json()["tickets"])
    assert _remaining(client, o_tok, oid, eid, tid) == 0
    assert_error(post_order(client, b_tok, eid, lines((tt, 1))), 409, "sold_out")
    late_orders = list_me_orders(client, late_tok)
    assert [o["status"] for o in late_orders] == ["pending"]

    # Only when the list is empty does the unit go back on sale.
    assert cancel_order(client, late_tok, late_orders[0]["id"]).status_code == 200
    assert _remaining(client, o_tok, oid, eid, tid) == 1
    assert post_order(client, b_tok, eid, lines((tt, 1))).status_code == 201
    assert _remaining(client, o_tok, oid, eid, tid) == 0
    assert reconcile_rows() == []
