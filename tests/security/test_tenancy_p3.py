"""Tenancy and error priority for the P3 routes: R5, R6.

Routes: POST /orgs/{o}/orders/{order}/refunds, GET /orgs/{o}/ledger,
POST /orgs/{o}/events/{e}/cancel, POST /orgs/{o}/events/{e}/check-in,
POST/DELETE /events/{e}/ticket-types/{t}/waitlist, GET .../waitlist/me.

R5 order: 401 > 404 > 403 > 400 > 409.
Note (R5): refund checks are org 404 > order of this org 404 > owner/lead 403 >
body 400 > Idempotency-Key 400 > ticket not in this order 400 > 409s (DECISIONS 73).
The ledger's role check (403) comes before its list params (400). Waitlist routes
are not org routes: there is no 403; event/ticket type 404 comes before the 409s
(DECISIONS 79, 80).
Note (R6): a ticket of another tenant's order inside a refund body is "a ticket from
another order" (400), not 404: the order in the path is the caller's own.
"""

from __future__ import annotations

from conftest import (
    PAST_EVENT,
    assert_error,
    assert_ledger_page,
    auth,
    cancel_event,
    check_in,
    create_event,
    create_order,
    create_ticket_type,
    get_ledger,
    get_order,
    idem_key,
    join,
    join_waitlist,
    leave_waitlist,
    ledger_all,
    lines,
    new_member,
    owner_with_org,
    paid_order,
    post_refund,
    public_remaining,
    random_id,
    refund_tickets,
    register_user,
    sale_event,
    waitlist_me,
    waitlist_position,
)

BAD_JSON = b'{"ticket_ids": nope'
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


def _p3_routes(org_id, order_id, event_id, tt_id):
    """The 7 P3 routes as (method, path, has_body). The ledger carries ?limit=0."""
    o, r, e, t = org_id, order_id, event_id, tt_id
    return [
        ("POST", f"/api/orgs/{o}/orders/{r}/refunds", True),
        ("GET", f"/api/orgs/{o}/ledger?limit=0", False),
        ("POST", f"/api/orgs/{o}/events/{e}/cancel", False),
        ("POST", f"/api/orgs/{o}/events/{e}/check-in", True),
        ("POST", f"/api/events/{e}/ticket-types/{t}/waitlist", False),
        ("DELETE", f"/api/events/{e}/ticket-types/{t}/waitlist", False),
        ("GET", f"/api/events/{e}/ticket-types/{t}/waitlist/me", False),
    ]


class P3Tenant:
    def __init__(self, client):
        self.owner, self.o_tok, self.org = owner_with_org(client)
        self.oid = self.org["id"]
        self.staff, self.s_tok = new_member(client, self.o_tok, self.oid, "staff")
        self.ev, (self.tt, self.scarce) = sale_event(client, self.o_tok, self.oid, [
            {"name": "GA", "price_cents": 1000, "quantity": 20},
            {"name": "Scarce", "price_cents": 500, "quantity": 1},
        ])
        self.eid = self.ev["id"]
        self.draft = create_event(client, self.o_tok, self.oid, title="Draft")
        self.d_tt = create_ticket_type(client, self.o_tok, self.oid, self.draft["id"], quantity=1)
        self.buyer, self.b_tok = register_user(client)
        self.paid = paid_order(client, self.b_tok, self.eid, lines((self.tt, 3)))
        self.part = paid_order(client, self.b_tok, self.eid, lines((self.tt, 2)))
        refund_tickets(client, self.o_tok, self.oid, self.part["order"]["id"], self.part["tickets"][:1])
        self.full = paid_order(client, self.b_tok, self.eid, lines((self.tt, 1)))
        refund_tickets(client, self.o_tok, self.oid, self.full["order"]["id"], self.full["tickets"])
        self.pending = create_order(client, self.b_tok, self.eid, lines((self.tt, 1)))
        paid_order(client, self.b_tok, self.eid, lines((self.scarce, 1)))
        self.checked = self.paid["tickets"][2]
        assert check_in(client, self.s_tok, self.oid, self.eid, self.checked["code"]).status_code == 200
        self.gone, (self.g_tt,) = sale_event(client, self.o_tok, self.oid, [{"price_cents": 700, "quantity": 5}])
        self.g_paid = paid_order(client, self.b_tok, self.gone["id"], lines((self.g_tt, 1)))
        assert cancel_event(client, self.o_tok, self.oid, self.gone["id"]).status_code == 200
        self.past, (self.p_tt,) = sale_event(client, self.o_tok, self.oid, [{"quantity": 3}], **PAST_EVENT)
        self.waiter, self.w_tok = register_user(client)
        assert join(client, self.w_tok, self.eid, self.scarce["id"]) == 1
        # Org B with its own staff, event, paid order and sold-out ticket type.
        self.outsider, self.x_tok, self.org_b = owner_with_org(client)
        self.bid = self.org_b["id"]
        self.xs, self.xs_tok = new_member(client, self.x_tok, self.bid, "staff")
        self.ev_b, (self.tt_b, self.scarce_b) = sale_event(client, self.x_tok, self.bid, [
            {"price_cents": 600, "quantity": 10}, {"name": "One", "price_cents": 600, "quantity": 1}])
        self.bb, self.bb_tok = register_user(client)
        self.order_b = paid_order(client, self.bb_tok, self.ev_b["id"], lines((self.tt_b, 2)))
        paid_order(client, self.bb_tok, self.ev_b["id"], lines((self.scarce_b, 1)))

    def snapshot(self, client):
        orders = [get_order(client, self.b_tok, o["order"]["id"]).json()
                  for o in (self.paid, self.part, self.full, self.pending, self.g_paid)]
        events = [client.get(f"/api/orgs/{self.oid}/events/{e}", headers=auth(self.o_tok)).json()
                  for e in (self.eid, self.draft["id"], self.gone["id"], self.past["id"])]
        b_order = get_order(client, self.bb_tok, self.order_b["order"]["id"]).json()
        b_event = client.get(f"/api/orgs/{self.bid}/events/{self.ev_b['id']}", headers=auth(self.x_tok)).json()
        return (orders, events, ledger_all(client, self.o_tok, self.oid), b_order, b_event,
                ledger_all(client, self.x_tok, self.bid),
                waitlist_position(client, self.w_tok, self.eid, self.scarce["id"]),
                public_remaining(client, self.eid))


# --------------------------------------------------------------------------
# R5
# --------------------------------------------------------------------------

def test_error_priority_matrix_p3(client):
    t = P3Tenant(client)
    oid, eid = t.oid, t.eid
    o_tok, s_tok, b_tok, x_tok, xs_tok = t.o_tok, t.s_tok, t.b_tok, t.x_tok, t.xs_tok
    paid_id, part_id, full_id = t.paid["order"]["id"], t.part["order"]["id"], t.full["order"]["id"]
    before = t.snapshot(client)

    # 1. 401 first: no token or a bad one, with bad bodies, whatever the ids.
    for ids in ((random_id(), random_id(), random_id(), random_id()),
                (oid, paid_id, eid, t.tt["id"]),
                ("x", "y", "z", "w"),
                (oid, full_id, t.gone["id"], t.scarce["id"]),
                (t.bid, t.order_b["order"]["id"], t.draft["id"], t.d_tt["id"])):
        for method, path, has_body in _p3_routes(*ids):
            for headers in ({}, {"Authorization": "Bearer not-a-real-token"}, {"Authorization": "Basic abc"}):
                r = _send(client, method, path, raw=BAD_JSON if has_body else None, headers=headers)
                assert_error(r, 401, "unauthenticated")

    # 2. 404 before 403, 400 and 409.
    # Outsiders (org B's owner and staff) and the buyer (an attendee) on org A's org routes.
    for tok in (x_tok, xs_tok, b_tok):
        for method, path, has_body in _p3_routes(oid, paid_id, eid, t.tt["id"])[:4]:
            r = _send(client, method, path, token=tok, raw=BAD_JSON if has_body else None)
            assert_error(r, 404, "not_found")
        assert_error(post_refund(client, tok, oid, full_id, t.full["tickets"]), 404, "not_found")
        assert_error(cancel_event(client, tok, oid, t.gone["id"]), 404, "not_found")
        assert_error(check_in(client, tok, oid, eid, t.checked["code"]), 404, "not_found")
    # Members on unknown or malformed nested ids, with bad bodies.
    for tok in (o_tok, s_tok):
        for bad in (random_id(), "not-an-id"):
            assert_error(_send(client, "POST", f"/api/orgs/{oid}/orders/{bad}/refunds", token=tok, raw=BAD_JSON),
                         404, "not_found")
            assert_error(post_refund(client, tok, oid, bad, [], key=None), 404, "not_found")
            assert_error(cancel_event(client, tok, oid, bad), 404, "not_found")
            assert_error(_send(client, "POST", f"/api/orgs/{oid}/events/{bad}/check-in", token=tok, raw=BAD_JSON),
                         404, "not_found")
        # Unknown org.
        for method, path, has_body in _p3_routes(random_id(), paid_id, eid, t.tt["id"])[:4]:
            assert_error(_send(client, method, path, token=tok, raw=BAD_JSON if has_body else None),
                         404, "not_found")
    # Org B's order under org A's path (A's owner and staff): 404, even with bad bodies.
    for tok in (o_tok, s_tok):
        assert_error(_send(client, "POST", f"/api/orgs/{oid}/orders/{t.order_b['order']['id']}/refunds",
                           token=tok, raw=BAD_JSON), 404, "not_found")
    # Waitlist: unknown, draft, cancelled event or foreign ticket type is 404 before any 409.
    for tok in (b_tok, o_tok, t.w_tok):
        for e, tt in ((random_id(), t.scarce["id"]), (t.draft["id"], t.d_tt["id"]), (t.gone["id"], t.g_tt["id"]),
                      (eid, t.d_tt["id"]), (eid, t.scarce_b["id"]), (t.ev_b["id"], t.scarce["id"]),
                      ("x", "y")):
            assert_error(join_waitlist(client, tok, e, tt), 404, "not_found")
            assert_error(leave_waitlist(client, tok, e, tt), 404, "not_found")
            assert_error(waitlist_me(client, tok, e, tt), 404, "not_found")

    # 3. 403 before 400 and 409: staff on owner-only refunds, cancel, ledger.
    staff_refunds = [
        _send(client, "POST", f"/api/orgs/{oid}/orders/{paid_id}/refunds", token=s_tok, raw=BAD_JSON,
              headers={"Idempotency-Key": idem_key()}),
        post_refund(client, s_tok, oid, paid_id, t.paid["tickets"][:1], key=None),
        post_refund(client, s_tok, oid, paid_id, t.paid["tickets"][:1], key="a" * 300),
        post_refund(client, s_tok, oid, paid_id, t.order_b["tickets"]),          # foreign ticket
        post_refund(client, s_tok, oid, paid_id, []),
        post_refund(client, s_tok, oid, full_id, t.full["tickets"]),              # refunded: would be 409
        post_refund(client, s_tok, oid, part_id, t.part["tickets"][:1]),          # void: would be 409
        post_refund(client, s_tok, oid, paid_id, [t.checked]),                    # checked in: would be 409
    ]
    for r in staff_refunds:
        assert_error(r, 403, "forbidden")
    assert_error(cancel_event(client, s_tok, oid, eid), 403, "forbidden")
    assert_error(cancel_event(client, s_tok, oid, t.gone["id"]), 403, "forbidden")    # cancelled: would be 409
    for params in ({}, {"limit": 0}, {"limit": "abc"}, {"cursor": "bogus"}):
        assert_error(get_ledger(client, s_tok, oid, **params), 403, "forbidden")

    # 4. 400 before 409.
    for order_id in (paid_id, full_id, part_id):
        r = _send(client, "POST", f"/api/orgs/{oid}/orders/{order_id}/refunds", token=o_tok, raw=BAD_JSON,
                  headers={"Idempotency-Key": idem_key()})
        assert_error(r, 400, "validation_error")
        assert_error(post_refund(client, o_tok, oid, order_id, body={"ticket_ids": "x"}), 400, "validation_error")
        assert_error(post_refund(client, o_tok, oid, order_id, []), 400, "validation_error")
        assert_error(post_refund(client, o_tok, oid, order_id, t.order_b["tickets"]), 400, "validation_error")
        assert_error(post_refund(client, o_tok, oid, order_id, [random_id()]), 400, "validation_error")
    assert_error(post_refund(client, o_tok, oid, full_id, t.full["tickets"], key=None), 400, "validation_error")
    assert_error(post_refund(client, o_tok, oid, part_id, t.part["tickets"][:1], key=None), 400, "validation_error")
    assert_error(post_refund(client, o_tok, oid, paid_id, [t.checked], key=b"caf\xc3\xa9"), 400, "validation_error")
    # A foreign ticket next to a void one: 400.
    assert_error(post_refund(client, o_tok, oid, part_id, t.part["tickets"][:1] + t.paid["tickets"][:1]),
                 400, "validation_error")
    for params in ({"limit": 0}, {"limit": -5}, {"limit": "abc"}, {"cursor": "bogus"}, {"cursor": "x" * 500}):
        assert_error(get_ledger(client, o_tok, oid, **params), 400, "validation_error")
    for tok in (o_tok, s_tok):
        for e in (eid, t.gone["id"]):
            assert_error(_send(client, "POST", f"/api/orgs/{oid}/events/{e}/check-in", token=tok, raw=BAD_JSON),
                         400, "validation_error")
            assert_error(check_in(client, tok, oid, e, body={}), 400, "validation_error")
            assert_error(check_in(client, tok, oid, e, body={"code": t.checked["code"], "x": 1}),
                         400, "validation_error")

    # 5. 409 last.
    assert_error(post_refund(client, o_tok, oid, full_id, t.full["tickets"]), 409, "invalid_order_state")
    assert_error(post_refund(client, o_tok, oid, part_id, t.part["tickets"][:1]), 409, "already_refunded")
    assert_error(post_refund(client, o_tok, oid, paid_id, [t.checked]), 409, "ticket_checked_in")
    assert_error(cancel_event(client, o_tok, oid, t.gone["id"]), 409, "event_cancelled")
    for tok in (o_tok, s_tok):
        assert_error(check_in(client, tok, oid, eid, t.checked["code"]), 409, "already_checked_in")
        assert_error(check_in(client, tok, oid, t.gone["id"], t.g_paid["tickets"][0]["code"]), 409, "ticket_void")
        assert_error(check_in(client, tok, oid, eid, t.part["tickets"][0]["code"]), 409, "ticket_void")
    assert_error(join_waitlist(client, b_tok, eid, t.tt["id"]), 409, "not_sold_out")
    assert_error(join_waitlist(client, t.w_tok, eid, t.scarce["id"]), 409, "already_on_waitlist")
    assert_error(join_waitlist(client, b_tok, t.past["id"], t.p_tt["id"]), 409, "sales_closed")
    # And the same requests from someone further up the order get the earlier code.
    assert_error(post_refund(client, s_tok, oid, full_id, t.full["tickets"]), 403, "forbidden")
    assert_error(post_refund(client, x_tok, oid, full_id, t.full["tickets"]), 404, "not_found")
    assert_error(post_refund(client, None, oid, full_id, t.full["tickets"]), 401, "unauthenticated")
    assert_error(cancel_event(client, None, oid, t.gone["id"]), 401, "unauthenticated")
    assert_error(join_waitlist(client, None, t.past["id"], t.p_tt["id"]), 401, "unauthenticated")

    # None of the failing requests changed anything.
    assert t.snapshot(client) == before


# --------------------------------------------------------------------------
# R6
# --------------------------------------------------------------------------

def test_cross_tenant_404_matrix_p3(client):
    t = P3Tenant(client)
    oid, bid, eid = t.oid, t.bid, t.eid
    o_tok, s_tok, x_tok, xs_tok = t.o_tok, t.s_tok, t.x_tok, t.xs_tok
    paid_id, b_order_id = t.paid["order"]["id"], t.order_b["order"]["id"]
    ev_b = t.ev_b["id"]
    before = t.snapshot(client)

    unknown_refund = post_refund(client, x_tok, random_id(), random_id(), [random_id()])
    unknown_ledger = get_ledger(client, x_tok, random_id())
    unknown_cancel = cancel_event(client, x_tok, random_id(), random_id())
    unknown_checkin = check_in(client, x_tok, random_id(), random_id(), "code")
    for r in (unknown_refund, unknown_ledger, unknown_cancel, unknown_checkin):
        assert_error(r, 404, "not_found")

    # 1. Org B's owner and staff on org A's real resources with valid input: 404, same as unknown.
    for tok in (x_tok, xs_tok):
        r = post_refund(client, tok, oid, paid_id, t.paid["tickets"][:1])
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_refund.json()
        r = get_ledger(client, tok, oid)
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_ledger.json()
        r = cancel_event(client, tok, oid, eid)
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_cancel.json()
        r = check_in(client, tok, oid, eid, t.paid["tickets"][0]["code"])
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_checkin.json()

    # 2. Parent scoping: org A's ids under org B's path (caller: B's owner), and the reverse.
    scoped = [
        (x_tok, lambda: post_refund(client, x_tok, bid, paid_id, t.paid["tickets"][:1])),
        (x_tok, lambda: cancel_event(client, x_tok, bid, eid)),
        (x_tok, lambda: check_in(client, x_tok, bid, eid, t.paid["tickets"][0]["code"])),
        (x_tok, lambda: check_in(client, x_tok, bid, ev_b, t.paid["tickets"][0]["code"])),  # A's code at B's event
        (o_tok, lambda: post_refund(client, o_tok, oid, b_order_id, t.order_b["tickets"])),
        (s_tok, lambda: post_refund(client, s_tok, oid, b_order_id, t.order_b["tickets"])),
        (o_tok, lambda: cancel_event(client, o_tok, oid, ev_b)),
        (s_tok, lambda: cancel_event(client, s_tok, oid, ev_b)),
        (o_tok, lambda: check_in(client, o_tok, oid, ev_b, t.order_b["tickets"][0]["code"])),
        (o_tok, lambda: check_in(client, o_tok, oid, eid, t.order_b["tickets"][0]["code"])),  # B's code at A's event
        (s_tok, lambda: check_in(client, s_tok, oid, eid, t.order_b["tickets"][1]["code"])),
    ]
    for _, call in scoped:
        assert_error(call(), 404, "not_found")
    # A ticket of B's order in a refund of A's own order: 400 (a ticket from another order).
    assert_error(post_refund(client, o_tok, oid, paid_id, t.order_b["tickets"][:1]), 400, "validation_error")
    assert_error(post_refund(client, x_tok, bid, b_order_id, t.paid["tickets"][:1]), 400, "validation_error")

    # 3. Waitlist: a ticket type of one org under the other org's event is 404 for anyone.
    for tok in (o_tok, x_tok, t.w_tok, t.bb_tok):
        for e, tt in ((eid, t.scarce_b["id"]), (ev_b, t.scarce["id"])):
            assert_error(join_waitlist(client, tok, e, tt), 404, "not_found")
            assert_error(leave_waitlist(client, tok, e, tt), 404, "not_found")
            assert_error(waitlist_me(client, tok, e, tt), 404, "not_found")

    # 4. Each ledger only holds its own org's entries.
    a_entries, a_summary = ledger_all(client, o_tok, oid)
    b_entries, b_summary = ledger_all(client, x_tok, bid)
    a_events = {eid, t.gone["id"]}
    assert a_entries and {e["event_id"] for e in a_entries} <= a_events
    assert {e["event_id"] for e in b_entries} == {ev_b}
    assert b_summary == {"gross_cents": 1800, "refunded_cents": 0, "net_cents": 1800,
                         "fees_cents": 0, "tax_cents": 0}
    assert not ({e["id"] for e in a_entries} & {e["id"] for e in b_entries})
    assert_ledger_page(get_ledger(client, x_tok, bid))

    # Nothing changed in either org.
    assert t.snapshot(client) == before
