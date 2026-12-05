"""Refunds and ledger contract: F1-F6, the ledger half of F7, L1, L2.

Shapes follow DECISIONS 72-76: `201 {refund, order}`, refund
`{id, order_id, amount_cents, ticket_ids, created_at}` with ticket_ids in issue
order, ledger entry `{id, order_id, event_id, refund_id, type, amount_cents,
created_at}`, ledger page `{items, next_cursor, summary}`.

Note (F2): a pending, cancelled or expired order has no tickets, so any ticket id
sent for it is "a ticket from another order" (400), which comes before
invalid_order_state (409) by the spec's 400-before-409 rule (DECISIONS 73). The
409 invalid_order_state for those states can't be observed through the API.
Note (F2/F5): a refunded or partially refunded order goes through the ticket checks,
so refunding a void ticket again is already_refunded; when tickets are both void and
checked in, already_refunded wins (DECISIONS 73, revised in the contract audit).
Note (F3): an explicit refund of free tickets writes a 0-cent refund entry (PLAN 5.10,
DECISIONS 75); the amount uses the ticket's issue price, not a later price PATCH.
Note (F6): refund idempotency keys are per user and shared with order creation
(DECISIONS 74), so a key already used to create an order is idempotency_conflict.
Note (F7): only the ledger half lives here; the `order.refunded` webhook half is P4.
"""

from __future__ import annotations

from collections import Counter

from conftest import (
    UUID4_RE,
    assert_error,
    assert_json,
    assert_ledger_page,
    assert_no_5xx,
    assert_order_shape,
    assert_refund_shape,
    assert_ticket_shape,
    assert_ts,
    auth,
    backdate_order,
    cancel_event,
    cancel_order,
    check_in,
    create_order,
    fire_parallel,
    get_ledger,
    get_order,
    idem_key,
    ledger_all,
    ledger_rows,
    lines,
    list_me_tickets,
    new_member,
    owner_with_org,
    paid_order,
    poll_until,
    post_order,
    post_refund,
    psql_status,
    public_remaining,
    random_id,
    reconcile_rows,
    refund_tickets,
    register_user,
    sale_event,
    _uuid_lit,
)

BAD_JSON = b'{"ticket_ids": nope'


class Shop:
    """Org with owner + staff, one far-future published event with three ticket
    types (A 1500, B 700, Free 0), a buyer, and an outsider owning org X with a paid order."""

    def __init__(self, client):
        self.owner, self.o_tok, self.org = owner_with_org(client)
        self.oid = self.org["id"]
        self.staff, self.s_tok = new_member(client, self.o_tok, self.oid, "staff")
        self.ev, (self.a, self.b, self.f) = sale_event(client, self.o_tok, self.oid, [
            {"name": "A", "price_cents": 1500, "quantity": 20},
            {"name": "B", "price_cents": 700, "quantity": 20},
            {"name": "Free", "price_cents": 0, "quantity": 20},
        ])
        self.eid = self.ev["id"]
        self.buyer, self.b_tok = register_user(client)
        self.outsider, self.x_tok, self.org_x = owner_with_org(client)
        self.ev_x, (self.tt_x,) = sale_event(client, self.x_tok, self.org_x["id"],
                                             [{"price_cents": 900, "quantity": 10}])
        _, self.xb_tok = register_user(client)
        self.order_x = paid_order(client, self.xb_tok, self.ev_x["id"], lines((self.tt_x, 1)))


def _order(client, tok, order_id):
    r = get_order(client, tok, order_id)
    assert r.status_code == 200, r.text
    return r.json()


def _statuses(client, tok, order_id):
    return [t["status"] for t in _order(client, tok, order_id)["tickets"]]


# --------------------------------------------------------------------------
# F1
# --------------------------------------------------------------------------

def test_refund_owner_only(client):
    s = Shop(client)
    oid = s.oid
    paid = paid_order(client, s.b_tok, s.eid, lines((s.a, 2)))
    order_id = paid["order"]["id"]
    t1, t2 = paid["tickets"]
    before = _order(client, s.b_tok, order_id)
    rem_before = public_remaining(client, s.eid)

    # 401 first.
    for tok in (None, "not-a-real-token"):
        assert_error(post_refund(client, tok, oid, order_id, [t1]), 401, "unauthenticated")
    # Staff (in no team): 403, also with a bad body or no key.
    assert_error(post_refund(client, s.s_tok, oid, order_id, [t1]), 403, "forbidden")
    assert_error(post_refund(client, s.s_tok, oid, order_id, body={"bogus": 1}), 403, "forbidden")
    assert_error(post_refund(client, s.s_tok, oid, order_id, [t1], key=None), 403, "forbidden")
    r = client.post(f"/api/orgs/{oid}/orders/{order_id}/refunds", content=BAD_JSON,
                    headers={**auth(s.s_tok), "Content-Type": "application/json", "Idempotency-Key": idem_key()})
    assert_error(r, 403, "forbidden")
    # The buyer (an attendee of this org) and another org's owner: 404.
    for tok in (s.b_tok, s.x_tok):
        assert_error(post_refund(client, tok, oid, order_id, [t1]), 404, "not_found")

    # Nothing changed.
    assert _order(client, s.b_tok, order_id) == before
    assert ledger_rows(order_id) == [("payment", 3000)]
    assert public_remaining(client, s.eid) == rem_before

    # The owner refunds.
    r = post_refund(client, s.o_tok, oid, order_id, [t1])
    assert r.status_code == 201, r.text
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == {"refund", "order"}, body
    assert_refund_shape(body["refund"], order_id=order_id, amount=1500, ticket_ids=[t1])
    assert_order_shape(body["order"], status="partially_refunded", event_id=s.eid, user_id=s.buyer["id"])

    # A second owner may refund too; demoted to staff, they may not.
    o2, o2_tok = new_member(client, s.o_tok, oid, "owner")
    body2 = refund_tickets(client, o2_tok, oid, order_id, [t2])
    assert_refund_shape(body2["refund"], order_id=order_id, amount=1500, ticket_ids=[t2])
    assert body2["order"]["status"] == "refunded"
    other = paid_order(client, s.b_tok, s.eid, lines((s.b, 1)))
    r = client.patch(f"/api/orgs/{oid}/members/{o2['id']}", json={"role": "staff"}, headers=auth(s.o_tok))
    assert r.status_code == 200, r.text
    assert_error(post_refund(client, o2_tok, oid, other["order"]["id"], other["tickets"]), 403, "forbidden")
    assert ledger_rows(other["order"]["id"]) == [("payment", 700)]
    assert ledger_rows(order_id) == [("payment", 3000), ("refund", 1500), ("refund", 1500)]


# --------------------------------------------------------------------------
# F2
# --------------------------------------------------------------------------

def test_refund_state(client):
    s = Shop(client)
    oid, o_tok = s.oid, s.o_tok
    paid = paid_order(client, s.b_tok, s.eid, lines((s.a, 2)))
    order_id = paid["order"]["id"]
    t1, t2 = paid["tickets"]

    # paid -> partially_refunded -> refunded: both source states are refundable.
    r1 = refund_tickets(client, o_tok, oid, order_id, [t1])
    assert r1["order"]["status"] == "partially_refunded"
    r2 = refund_tickets(client, o_tok, oid, order_id, [t2])
    assert r2["order"]["status"] == "refunded"

    # refunded: the tickets are void, so 409 already_refunded; nothing written.
    for tickets in ([t1], [t2], [t1, t2]):
        assert_error(post_refund(client, o_tok, oid, order_id, tickets), 409, "already_refunded")
    assert ledger_rows(order_id) == [("payment", 3000), ("refund", 1500), ("refund", 1500)]

    # Pending, cancelled and expired orders have no tickets: any ticket id is 400 (see note).
    pending = create_order(client, s.b_tok, s.eid, lines((s.a, 1)))["order"]
    cancelled = create_order(client, s.b_tok, s.eid, lines((s.a, 1)))["order"]
    assert cancel_order(client, s.b_tok, cancelled["id"]).status_code == 200
    expired = create_order(client, s.b_tok, s.eid, lines((s.a, 1)))["order"]
    backdate_order(expired["id"])
    poll_until(lambda: (lambda st: (st == "expired", st))(_order(client, s.b_tok, expired["id"])["order"]["status"]))
    other = paid_order(client, s.b_tok, s.eid, lines((s.b, 1)))
    for o in (pending, cancelled, expired):
        for tickets in ([other["tickets"][0]], [random_id()], [t1]):
            assert_error(post_refund(client, o_tok, oid, o["id"], tickets), 400, "validation_error")
        assert ledger_rows(o["id"]) == []
    assert _order(client, s.b_tok, pending["id"])["order"]["status"] == "pending"
    assert _order(client, s.b_tok, cancelled["id"])["order"]["status"] == "cancelled"
    assert _order(client, s.b_tok, expired["id"])["order"]["status"] == "expired"

    # A free order is `paid`, so it is refundable (amount 0).
    free = create_order(client, s.b_tok, s.eid, lines((s.f, 2)))
    assert free["order"]["status"] == "paid"
    fr = refund_tickets(client, o_tok, oid, free["order"]["id"], free["tickets"][:1])
    assert_refund_shape(fr["refund"], amount=0)
    assert fr["order"]["status"] == "partially_refunded"

    # An order refunded by an event cancellation is `refunded` with void tickets: already_refunded.
    ev2, (tt2,) = sale_event(client, o_tok, oid, [{"price_cents": 400, "quantity": 5}])
    p2 = paid_order(client, s.b_tok, ev2["id"], lines((tt2, 2)))
    assert cancel_event(client, o_tok, oid, ev2["id"]).status_code == 200
    assert _order(client, s.b_tok, p2["order"]["id"])["order"]["status"] == "refunded"
    assert_error(post_refund(client, o_tok, oid, p2["order"]["id"], p2["tickets"][:1]), 409, "already_refunded")
    assert ledger_rows(p2["order"]["id"]) == [("payment", 800), ("refund", 800)]
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# F3
# --------------------------------------------------------------------------

def test_refund_amount_release(client):
    s = Shop(client)
    oid, o_tok = s.oid, s.o_tok
    paid = paid_order(client, s.b_tok, s.eid, lines((s.a, 2), (s.b, 1)))
    order_id = paid["order"]["id"]
    assert paid["order"]["total_cents"] == 3700
    by_tt = {}
    for t in paid["tickets"]:
        by_tt.setdefault(t["ticket_type_id"], []).append(t)
    a1, a2 = by_tt[s.a["id"]]
    (b1,) = by_tt[s.b["id"]]
    assert public_remaining(client, s.eid) == {s.a["id"]: 18, s.b["id"]: 19, s.f["id"]: 20}

    # One A and one B, sent in reverse issue order: amount is the sum, ids come back in issue order.
    issue_order = [t["id"] for t in paid["tickets"]]
    want_ids = [i for i in issue_order if i in (a1["id"], b1["id"])]
    body = refund_tickets(client, o_tok, oid, order_id, [b1["id"], a1["id"]])
    refund = body["refund"]
    assert_refund_shape(refund, order_id=order_id, amount=2200, ticket_ids=want_ids)
    order = body["order"]
    assert_order_shape(order, status="partially_refunded", event_id=s.eid, user_id=s.buyer["id"])
    assert order["total_cents"] == 3700                      # the order total never changes
    assert order["paid_at"] == paid["order"]["paid_at"]
    assert order["items"] == paid["order"]["items"]

    # Tickets: refunded ones void, the other one valid; inventory released.
    g = _order(client, s.b_tok, order_id)
    assert g["order"] == order
    assert [t["id"] for t in g["tickets"]] == issue_order     # void tickets still listed, in issue order
    st = {t["id"]: t["status"] for t in g["tickets"]}
    assert st == {a1["id"]: "void", a2["id"]: "valid", b1["id"]: "void"}
    for t in g["tickets"]:
        assert_ticket_shape(t, order_id=order_id, holder=s.buyer)
    assert public_remaining(client, s.eid) == {s.a["id"]: 19, s.b["id"]: 20, s.f["id"]: 20}
    mine = {t["id"]: t["status"] for t in list_me_tickets(client, s.b_tok)}
    assert mine == st

    # A later price change does not change what a refund pays back (issue price).
    r = client.patch(f"/api/orgs/{oid}/events/{s.eid}/ticket-types/{s.a['id']}", json={"price_cents": 9999},
                     headers=auth(o_tok))
    assert r.status_code == 200, r.text
    body2 = refund_tickets(client, o_tok, oid, order_id, [a2, a2])   # duplicates collapse (DECISIONS 72)
    assert_refund_shape(body2["refund"], order_id=order_id, amount=1500, ticket_ids=[a2["id"]])
    assert body2["order"]["status"] == "refunded"
    assert body2["refund"]["id"] != refund["id"]
    assert public_remaining(client, s.eid) == {s.a["id"]: 20, s.b["id"]: 20, s.f["id"]: 20}

    # The released units are on public sale again: buy the whole ticket type.
    _, n_tok = register_user(client)
    o = create_order(client, n_tok, s.eid, lines((s.a, 10)))
    assert o["order"]["total_cents"] == 99990
    create_order(client, n_tok, s.eid, lines((s.a, 10)))
    assert public_remaining(client, s.eid)[s.a["id"]] == 0

    # Ledger: one payment, two refund entries with the refund amounts.
    assert ledger_rows(order_id) == [("payment", 3700), ("refund", 1500), ("refund", 2200)]

    # Free tickets: a 0-cent refund entry.
    free = create_order(client, s.b_tok, s.eid, lines((s.f, 3)))
    fr = refund_tickets(client, o_tok, oid, free["order"]["id"], free["tickets"])
    assert_refund_shape(fr["refund"], amount=0, ticket_ids=[t["id"] for t in free["tickets"]])
    assert fr["order"]["status"] == "refunded"
    assert ledger_rows(free["order"]["id"]) == [("refund", 0)]
    assert public_remaining(client, s.eid)[s.f["id"]] == 20
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# F4
# --------------------------------------------------------------------------

def test_refund_status(client):
    s = Shop(client)
    oid, o_tok = s.oid, s.o_tok
    paid = paid_order(client, s.b_tok, s.eid, lines((s.b, 3)))
    order_id = paid["order"]["id"]
    t = paid["tickets"]

    expected = [("partially_refunded", ["void", "valid", "valid"]),
                ("partially_refunded", ["void", "void", "valid"]),
                ("refunded", ["void", "void", "void"])]
    for i, (status, statuses) in enumerate(expected):
        body = refund_tickets(client, o_tok, oid, order_id, [t[i]])
        assert body["order"]["status"] == status
        g = _order(client, s.b_tok, order_id)
        assert g["order"]["status"] == status
        assert g["order"] == body["order"]
        assert [x["status"] for x in g["tickets"]] == statuses
        assert_ts(g["order"]["paid_at"])
        assert g["order"]["total_cents"] == 2100

    # All tickets at once: straight to refunded.
    p2 = paid_order(client, s.b_tok, s.eid, lines((s.a, 2), (s.b, 2)))
    body = refund_tickets(client, o_tok, oid, p2["order"]["id"], p2["tickets"])
    assert_refund_shape(body["refund"], amount=4400, ticket_ids=[x["id"] for x in p2["tickets"]])
    assert body["order"]["status"] == "refunded"
    assert _statuses(client, s.b_tok, p2["order"]["id"]) == ["void"] * 4

    # The org order list and /me/orders show the new statuses.
    org_list = client.get(f"/api/orgs/{oid}/orders", headers=auth(o_tok)).json()["items"]
    assert {o["id"]: o["status"] for o in org_list} == {order_id: "refunded", p2["order"]["id"]: "refunded"}
    me = client.get("/api/me/orders", headers=auth(s.b_tok)).json()["items"]
    assert [o["status"] for o in me] == ["refunded", "refunded"]


# --------------------------------------------------------------------------
# F5
# --------------------------------------------------------------------------

def test_refund_errors_atomic(client):
    s = Shop(client)
    oid, o_tok = s.oid, s.o_tok
    x = paid_order(client, s.b_tok, s.eid, lines((s.a, 4)))
    xid = x["order"]["id"]
    x1, x2, x3, x4 = x["tickets"]
    _, y_tok = register_user(client)
    y = paid_order(client, y_tok, s.eid, lines((s.a, 1)))
    y1 = y["tickets"][0]
    foreign_org_ticket = s.order_x["tickets"][0]

    def state():
        return (_order(client, s.b_tok, xid), _order(client, y_tok, y["order"]["id"]),
                public_remaining(client, s.eid), ledger_rows(xid))

    before = state()
    path = f"/api/orgs/{oid}/orders/{xid}/refunds"

    # 400: tickets of another order (same event, another org), unknown or malformed ids,
    # bad shapes. A mix of good and bad tickets refunds nothing.
    bad_lists = [[x1, y1], [y1], [foreign_org_ticket], [x1["id"], random_id()], [random_id()],
                 ["not-a-ticket-id"], [x1["id"], ""], []]
    for ids in bad_lists:
        assert_error(post_refund(client, o_tok, oid, xid, ids), 400, "validation_error")
    for body in ({}, {"ticket_ids": x1["id"]}, {"ticket_ids": [1]}, {"ticket_ids": None},
                 {"ticket_ids": [x1["id"]], "extra": True}, {"ticket_ids": [{"id": x1["id"]}]}, [x1["id"]]):
        assert_error(post_refund(client, o_tok, oid, xid, body=body), 400, "validation_error")
    r = client.post(path, content=BAD_JSON,
                    headers={**auth(o_tok), "Content-Type": "application/json", "Idempotency-Key": idem_key()})
    assert_error(r, 400, "validation_error")
    # Idempotency-Key is required and well formed.
    assert_error(post_refund(client, o_tok, oid, xid, [x1], key=None), 400, "validation_error")
    assert_error(post_refund(client, o_tok, oid, xid, [x1], key="a" * 256), 400, "validation_error")
    assert_error(post_refund(client, o_tok, oid, xid, [x1], key=""), 400, "validation_error")
    assert state() == before

    # A failed request does not use up its key.
    key = idem_key()
    assert_error(post_refund(client, o_tok, oid, xid, [x1, y1], key=key), 400, "validation_error")
    first = refund_tickets(client, o_tok, oid, xid, [x1], key=key)
    assert_refund_shape(first["refund"], amount=1500, ticket_ids=[x1["id"]])

    # Check in x3 at the door.
    r = check_in(client, s.s_tok, oid, s.eid, x3["code"])
    assert r.status_code == 200, r.text
    before = state()

    # 409s, and nothing is refunded when any ticket fails.
    assert_error(post_refund(client, o_tok, oid, xid, [x1]), 409, "already_refunded")
    assert_error(post_refund(client, o_tok, oid, xid, [x2, x1]), 409, "already_refunded")
    assert_error(post_refund(client, o_tok, oid, xid, [x3]), 409, "ticket_checked_in")
    assert_error(post_refund(client, o_tok, oid, xid, [x2, x3, x4]), 409, "ticket_checked_in")
    assert_error(post_refund(client, o_tok, oid, xid, [x1, x3]), 409, "already_refunded")   # void wins
    # 400 beats 409: a foreign ticket next to a void and a checked-in one.
    assert_error(post_refund(client, o_tok, oid, xid, [x1, x3, y1]), 400, "validation_error")
    assert state() == before
    assert [t["status"] for t in before[0]["tickets"]] == ["void", "valid", "checked_in", "valid"]

    # The good tickets are still refundable afterwards.
    ok = refund_tickets(client, o_tok, oid, xid, [x2, x4])
    assert_refund_shape(ok["refund"], amount=3000, ticket_ids=[x2["id"], x4["id"]])
    assert ok["order"]["status"] == "partially_refunded"     # x3 is checked in, not void
    assert ledger_rows(xid) == [("payment", 6000), ("refund", 1500), ("refund", 3000)]
    assert [t["status"] for t in _order(client, s.b_tok, xid)["tickets"]] == ["void", "void", "checked_in", "void"]
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# F6
# --------------------------------------------------------------------------

def test_refund_idem_race(client):
    s = Shop(client)
    oid, o_tok = s.oid, s.o_tok
    paid = paid_order(client, s.b_tok, s.eid, lines((s.a, 5)))
    order_id = paid["order"]["id"]
    t = paid["tickets"]

    # Replay: same key and body returns the original 201 body, even after the order changed.
    key = idem_key()
    first = post_refund(client, o_tok, oid, order_id, [t[0]], key=key)
    assert first.status_code == 201, first.text
    refund_tickets(client, o_tok, oid, order_id, [t[1]])         # the order changes since
    for _ in range(2):
        again = post_refund(client, o_tok, oid, order_id, [t[0]], key=key)
        assert again.status_code == 201, again.text            # never already_refunded
        assert again.json() == first.json()
    assert again.json()["order"]["status"] == "partially_refunded"

    # Ticket order and duplicates don't make a body different.
    key2 = idem_key()
    r = post_refund(client, o_tok, oid, order_id, [t[2], t[3]], key=key2)
    assert r.status_code == 201, r.text
    for ids in ([t[3], t[2]], [t[2], t[3], t[2]]):
        rr = post_refund(client, o_tok, oid, order_id, ids, key=key2)
        assert rr.status_code == 201 and rr.json() == r.json(), rr.text

    # Same key, different body: 409 idempotency_conflict, nothing refunded.
    assert_error(post_refund(client, o_tok, oid, order_id, [t[4]], key=key), 409, "idempotency_conflict")
    assert_error(post_refund(client, o_tok, oid, order_id, [t[0], t[4]], key=key), 409, "idempotency_conflict")
    # A key the owner used to create an order is taken too (keys are per user, all routes).
    okey = idem_key()
    assert post_order(client, o_tok, s.eid, lines((s.b, 1)), key=okey).status_code == 201
    assert_error(post_refund(client, o_tok, oid, order_id, [t[4]], key=okey), 409, "idempotency_conflict")
    assert _statuses(client, s.b_tok, order_id) == ["void", "void", "void", "void", "valid"]

    # Keys are per user: another owner with the same key is a new request.
    _, o2_tok = new_member(client, o_tok, oid, "owner")
    assert_error(post_refund(client, o2_tok, oid, order_id, [t[0]], key=key), 409, "already_refunded")
    assert ledger_rows(order_id) == [("payment", 7500)] + [("refund", 1500)] * 2 + [("refund", 3000)]

    # 50 concurrent identical requests with one key: one refund, every response identical.
    p2 = paid_order(client, s.b_tok, s.eid, lines((s.b, 3)))
    p2_id = p2["order"]["id"]
    rkey = idem_key()
    rem = public_remaining(client, s.eid)[s.b["id"]]
    results = fire_parallel([
        (lambda c: post_refund(c, o_tok, oid, p2_id, p2["tickets"][:2], key=rkey)) for _ in range(50)
    ])
    assert_no_5xx(results, "same-key refund race")
    assert [r.status_code for r in results] == [201] * 50, Counter(r.status_code for r in results)
    bodies = [r.json() for r in results]
    assert all(b == bodies[0] for b in bodies)
    assert_refund_shape(bodies[0]["refund"], order_id=p2_id, amount=1400,
                        ticket_ids=[x["id"] for x in p2["tickets"][:2]])
    assert ledger_rows(p2_id) == [("payment", 2100), ("refund", 1400)]
    assert _statuses(client, s.b_tok, p2_id) == ["void", "void", "valid"]
    assert public_remaining(client, s.eid)[s.b["id"]] == rem + 2
    refund_ids = [e["refund_id"] for e in ledger_all(client, o_tok, oid)[0]
                  if e["order_id"] == p2_id and e["type"] == "refund"]
    assert refund_ids == [bodies[0]["refund"]["id"]]
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# F7 (ledger half; the order.refunded webhook half is P4)
# --------------------------------------------------------------------------

def test_refund_ledger_webhook(client):
    s = Shop(client)
    oid, o_tok = s.oid, s.o_tok
    p = paid_order(client, s.b_tok, s.eid, lines((s.a, 2), (s.b, 2)))
    pid = p["order"]["id"]
    t = p["tickets"]
    refunds = []
    key = idem_key()
    refunds.append(refund_tickets(client, o_tok, oid, pid, [t[0]], key=key)["refund"])
    refund_tickets(client, o_tok, oid, pid, [t[0]], key=key)                       # replay: no new entry
    assert_error(post_refund(client, o_tok, oid, pid, [t[0], t[1]]), 409, "already_refunded")  # failure: none
    refunds.append(refund_tickets(client, o_tok, oid, pid, [t[1], t[2]])["refund"])
    refunds.append(refund_tickets(client, o_tok, oid, pid, [t[3]])["refund"])

    entries, summary = ledger_all(client, o_tok, oid)
    mine = [e for e in entries if e["order_id"] == pid]
    assert [e["type"] for e in mine] == ["payment", "refund", "refund", "refund"]
    pay = mine[0]
    assert pay["amount_cents"] == 4400 and pay["refund_id"] is None and pay["event_id"] == s.eid
    for e, rf in zip(mine[1:], refunds):
        assert e["refund_id"] == rf["id"]
        assert e["amount_cents"] == rf["amount_cents"]
        assert e["event_id"] == s.eid and e["order_id"] == pid
    price = [x["price_cents"] for x in t]
    want_amounts = [price[0], price[1] + price[2], price[3]]
    assert sorted(price) == [700, 700, 1500, 1500]
    assert [rf["amount_cents"] for rf in refunds] == want_amounts
    assert len({rf["id"] for rf in refunds}) == 3
    assert ledger_rows(pid) == sorted([("payment", 4400)] + [("refund", a) for a in want_amounts])
    assert summary == {"gross_cents": 4400, "refunded_cents": 4400, "net_cents": 0,
                       "fees_cents": 0, "tax_cents": 0}


# --------------------------------------------------------------------------
# L1
# --------------------------------------------------------------------------

def test_ledger_summary(client):
    s = Shop(client)
    oid, o_tok = s.oid, s.o_tok
    ev2, (c,) = sale_event(client, o_tok, oid, [{"name": "C", "price_cents": 2000, "quantity": 10}])

    # Empty ledger first.
    empty = assert_ledger_page(get_ledger(client, o_tok, oid))
    assert empty == {"items": [], "next_cursor": None,
                     "summary": {"gross_cents": 0, "refunded_cents": 0, "net_cents": 0,
                                 "fees_cents": 0, "tax_cents": 0}}

    # Activity, in a known order. Pending, cancelled, expired and free orders write nothing.
    o1 = paid_order(client, s.b_tok, s.eid, lines((s.a, 2)))                     # payment 3000
    o2 = paid_order(client, s.b_tok, ev2["id"], lines((c, 1)))                   # payment 2000
    create_order(client, s.b_tok, s.eid, lines((s.b, 1)))                        # pending
    cx = create_order(client, s.b_tok, s.eid, lines((s.b, 1)))["order"]
    assert cancel_order(client, s.b_tok, cx["id"]).status_code == 200            # cancelled
    create_order(client, s.b_tok, s.eid, lines((s.f, 2)))                        # free: no entry
    r1 = refund_tickets(client, o_tok, oid, o1["order"]["id"], o1["tickets"][:1])["refund"]   # refund 1500
    o3 = paid_order(client, s.b_tok, s.eid, lines((s.b, 1)))                     # payment 700
    r2 = refund_tickets(client, o_tok, oid, o2["order"]["id"], o2["tickets"])["refund"]       # refund 2000
    r3 = refund_tickets(client, o_tok, oid, o3["order"]["id"], o3["tickets"])["refund"]       # refund 700
    expected = [
        ("payment", o1["order"]["id"], s.eid, None, 3000),
        ("payment", o2["order"]["id"], ev2["id"], None, 2000),
        ("refund", o1["order"]["id"], s.eid, r1["id"], 1500),
        ("payment", o3["order"]["id"], s.eid, None, 700),
        ("refund", o2["order"]["id"], ev2["id"], r2["id"], 2000),
        ("refund", o3["order"]["id"], s.eid, r3["id"], 700),
    ]
    want_summary = {"gross_cents": 5700, "refunded_cents": 4200, "net_cents": 1500,
                    "fees_cents": 0, "tax_cents": 0}

    # Another org's activity never shows up.
    _, xo_tok = register_user(client)
    paid_order(client, xo_tok, s.ev_x["id"], lines((s.tt_x, 2)))

    def as_tuples(items):
        return [(e["type"], e["order_id"], e["event_id"], e["refund_id"], e["amount_cents"]) for e in items]

    # Default page: everything, oldest first.
    page = assert_ledger_page(get_ledger(client, o_tok, oid))
    assert as_tuples(page["items"]) == expected
    assert page["next_cursor"] is None
    assert page["summary"] == want_summary
    stamps = [assert_ts(e["created_at"]) for e in page["items"]]
    assert stamps == sorted(stamps)
    assert len({e["id"] for e in page["items"]}) == 6

    # The summary covers the whole org on every page, whatever the cursor.
    for limit in (1, 2, 4):
        entries, summary = ledger_all(client, o_tok, oid, limit=limit)
        assert as_tuples(entries) == expected
        assert summary == want_summary
    p1 = assert_ledger_page(get_ledger(client, o_tok, oid, limit=1))
    assert len(p1["items"]) == 1 and p1["summary"] == want_summary
    p2 = assert_ledger_page(get_ledger(client, o_tok, oid, limit=5, cursor=p1["next_cursor"]))
    assert as_tuples(p2["items"]) == expected[1:]
    assert p2["summary"] == want_summary and p2["next_cursor"] is None

    # A second owner sees the same ledger.
    _, o2_tok = new_member(client, o_tok, oid, "owner")
    assert assert_ledger_page(get_ledger(client, o2_tok, oid)) == page

    # Staff (in no team): 403, also with a bad limit or cursor. Others: 404. No token: 401.
    for params in ({}, {"limit": 0}, {"cursor": "bogus"}):
        assert_error(get_ledger(client, s.s_tok, oid, **params), 403, "forbidden")
        assert_error(get_ledger(client, s.b_tok, oid, **params), 404, "not_found")
        assert_error(get_ledger(client, s.x_tok, oid, **params), 404, "not_found")
        assert_error(get_ledger(client, None, oid, **params), 401, "unauthenticated")
    assert_error(get_ledger(client, o_tok, random_id()), 404, "not_found")

    # The other org's ledger has only its own entry.
    x_page = assert_ledger_page(get_ledger(client, s.x_tok, s.org_x["id"]))
    assert [e["amount_cents"] for e in x_page["items"]] == [900, 1800]
    assert x_page["summary"] == {"gross_cents": 2700, "refunded_cents": 0, "net_cents": 2700,
                                   "fees_cents": 0, "tax_cents": 0}


# --------------------------------------------------------------------------
# L2
# --------------------------------------------------------------------------

def test_ledger_immutable_trigger(client):
    s = Shop(client)
    oid, o_tok = s.oid, s.o_tok
    p = paid_order(client, s.b_tok, s.eid, lines((s.a, 2)))
    pid = p["order"]["id"]
    refund_tickets(client, o_tok, oid, pid, p["tickets"][:1])
    rows = ledger_rows(pid)
    assert rows == [("payment", 3000), ("refund", 1500)]
    before = assert_ledger_page(get_ledger(client, o_tok, oid))
    lit = _uuid_lit(pid)

    # Each statement runs in a transaction that is rolled back if it somehow succeeds,
    # so a missing trigger fails the test without corrupting the DB.
    statements = [
        f"UPDATE ledger_entries SET amount_cents = amount_cents + 1 WHERE order_id = {lit}",
        f"UPDATE ledger_entries SET amount_cents = 0 WHERE order_id = {lit} AND type = 'refund'",
        f"UPDATE ledger_entries SET type = 'refund' WHERE order_id = {lit} AND type = 'payment'",
        f"DELETE FROM ledger_entries WHERE order_id = {lit}",
        f"DELETE FROM ledger_entries WHERE order_id = {lit} AND type = 'refund'",
    ]
    for stmt in statements:
        code, out, err = psql_status(f"BEGIN; {stmt}; ROLLBACK;")
        assert code != 0, f"ledger statement was allowed: {stmt!r} -> {out.strip()!r}"
        assert err.strip(), f"no error reported for {stmt!r}"

    assert ledger_rows(pid) == rows
    assert assert_ledger_page(get_ledger(client, o_tok, oid)) == before
    # Appending still works through the API.
    refund_tickets(client, o_tok, oid, pid, p["tickets"][1:])
    assert ledger_rows(pid) == [("payment", 3000), ("refund", 1500), ("refund", 1500)]
    assert all(UUID4_RE.match(e["id"]) for e in assert_ledger_page(get_ledger(client, o_tok, oid))["items"])
