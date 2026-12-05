"""Error priority and tenancy for the PB3 ticket routes: R5, R6.

Routes: GET /api/tickets/{id} and POST /api/tickets/{id}/transfer.

R5 order: 401 > 404 > 403 > 400 > 409.
Note (R5): both routes are holder-only (DECISIONS 106): anyone who isn't the current
holder gets 404, org owners and staff included, so these routes have no 403 case.
Transfer checks: 401 > not the holder 404 > body 400 > ticket_void > ticket_checked_in >
transfer_closed > transfer_limit_reached (DECISIONS 107). A non-holder never sees a 400
or a 409, whatever the body or the ticket's state.
Note (R5): the started-event ticket is bought before the start, then the event's UTC
start is moved into the past in the DB (no API path creates a ticket for a started event
before P4's CSV import).
Note (R6): every 404 from these routes has the same body as an unknown ticket id, so a
caller can't tell another tenant's (or another holder's) ticket from a missing one.
"""

from __future__ import annotations

from conftest import (
    assert_error,
    auth,
    backdate_event_start,
    check_in,
    fetch_ticket,
    get_order,
    get_ticket,
    lines,
    list_me_tickets,
    new_member,
    owner_with_org,
    paid_order,
    post_transfer,
    random_id,
    refund_tickets,
    register_user,
    sale_event,
    ticket_url,
    transfer_ticket,
    unique_email,
)

BAD_JSON = b'{"to_email": nope'
BAD_AUTH = ({}, {"Authorization": "Bearer not-a-real-token"}, {"Authorization": "Basic abc"})


class TicketTenant:
    """Org A (owner, staff) with a buyer's tickets in every state, plus org B with its own."""

    def __init__(self, client):
        self.owner, self.o_tok, self.org = owner_with_org(client)
        self.oid = self.org["id"]
        self.staff, self.s_tok = new_member(client, self.o_tok, self.oid, "staff")
        self.ev, (self.tt,) = sale_event(client, self.o_tok, self.oid, [
            {"name": "GA", "price_cents": 1500, "quantity": 50, "max_per_order": 10}])
        self.eid = self.ev["id"]
        self.buyer, self.b_tok = register_user(client)
        self.friend, self.f_tok = register_user(client)
        self.p = paid_order(client, self.b_tok, self.eid, lines((self.tt, 5)))
        self.order_id = self.p["order"]["id"]
        t_ok, t_moved, t_void, t_in, t_limit = self.p["tickets"]
        # t_ok: valid, held by the buyer.
        self.t_ok = t_ok
        # t_moved: passed on to the friend.
        self.t_moved = transfer_ticket(client, self.b_tok, t_moved["id"], self.friend["email"])
        # t_void: refunded.
        refund_tickets(client, self.o_tok, self.oid, self.order_id, [t_void])
        self.t_void = fetch_ticket(client, self.b_tok, t_void["id"])
        # t_in: checked in.
        r = check_in(client, self.s_tok, self.oid, self.eid, t_in["code"])
        assert r.status_code == 200, r.text
        self.t_in = r.json()["ticket"]
        # t_limit: buyer -> friend -> buyer -> friend, now at the limit, held by the friend.
        transfer_ticket(client, self.b_tok, t_limit["id"], self.friend["email"])
        transfer_ticket(client, self.f_tok, t_limit["id"], self.buyer["email"])
        self.t_limit = transfer_ticket(client, self.b_tok, t_limit["id"], self.friend["email"])
        assert self.t_limit["transfer_count"] == 3
        # t_late: an event that has started since the ticket was bought.
        self.late, (late_tt,) = sale_event(client, self.o_tok, self.oid, [{"name": "Late", "price_cents": 900}])
        self.t_late = paid_order(client, self.b_tok, self.late["id"], lines((late_tt, 1)))["tickets"][0]
        backdate_event_start(self.late["id"])
        # A user with no org and no tickets.
        self.nobody, self.z_tok = register_user(client)
        # Org B: owner, staff, an event and a buyer with a ticket.
        self.outsider, self.x_tok, self.org_b = owner_with_org(client)
        self.bid = self.org_b["id"]
        self.xs, self.xs_tok = new_member(client, self.x_tok, self.bid, "staff")
        self.ev_b, (self.tt_b,) = sale_event(client, self.x_tok, self.bid, [{"price_cents": 600}])
        self.buyer_b, self.b2_tok = register_user(client)
        self.pb = paid_order(client, self.b2_tok, self.ev_b["id"], lines((self.tt_b, 1)))
        self.t_b = self.pb["tickets"][0]

    def holder_views(self, client):
        """Every ticket as its holder sees it, plus both orders as their org owners see them."""
        mine = {
            self.b_tok: [self.t_ok, self.t_void, self.t_in, self.t_late],
            self.f_tok: [self.t_moved, self.t_limit],
            self.b2_tok: [self.t_b],
        }
        views = {tok: [fetch_ticket(client, tok, t["id"]) for t in ts] for tok, ts in mine.items()}
        orders = [get_order(client, self.o_tok, self.order_id).json(),
                  get_order(client, self.x_tok, self.pb["order"]["id"]).json()]
        return views, orders, {tok: list_me_tickets(client, tok) for tok in mine}


def _send(client, method, path, token=None, raw=None, body=None, headers=None):
    h = dict(headers or {})
    if token is not None:
        h.update(auth(token))
    if raw is not None:
        h["Content-Type"] = "application/json"
        return client.request(method, path, content=raw, headers=h)
    if body is not None:
        return client.request(method, path, json=body, headers=h)
    return client.request(method, path, headers=h)


# --------------------------------------------------------------------------
# R5
# --------------------------------------------------------------------------

def test_error_priority_matrix_transfer(client):
    t = TicketTenant(client)
    before = t.holder_views(client)
    every = (t.t_ok, t.t_moved, t.t_void, t.t_in, t.t_limit, t.t_late)

    # 1. 401 first, whatever the id, the ticket's state and the body.
    for tid in [x["id"] for x in every] + [t.t_b["id"], random_id(), "not-an-id"]:
        for headers in BAD_AUTH:
            assert_error(_send(client, "GET", ticket_url(tid), headers=headers), 401, "unauthenticated")
            assert_error(_send(client, "POST", ticket_url(tid, "/transfer"), raw=BAD_JSON, headers=headers),
                         401, "unauthenticated")
            assert_error(_send(client, "POST", ticket_url(tid, "/transfer"), body={},
                               headers=headers), 401, "unauthenticated")
            assert_error(_send(client, "POST", ticket_url(tid, "/transfer"),
                               body={"to_email": unique_email()}, headers=headers), 401, "unauthenticated")

    # 2. 404 before 400 and 409 for everyone who isn't the holder.
    # The buyer's tickets (every state): another user, org A's owner and staff, org B's
    # owner and staff, org B's buyer, and the friend.
    buyer_held = (t.t_ok, t.t_void, t.t_in, t.t_late)
    for tok in (t.z_tok, t.o_tok, t.s_tok, t.x_tok, t.xs_tok, t.b2_tok, t.f_tok):
        for tk in buyer_held:
            path = ticket_url(tk["id"], "/transfer")
            assert_error(get_ticket(client, tok, tk["id"]), 404, "not_found")
            assert_error(_send(client, "POST", path, token=tok, raw=BAD_JSON), 404, "not_found")
            assert_error(_send(client, "POST", path, token=tok), 404, "not_found")
            assert_error(post_transfer(client, tok, tk["id"], body={}), 404, "not_found")
            assert_error(post_transfer(client, tok, tk["id"], body={"to_email": "x", "extra": 1}), 404, "not_found")
            assert_error(post_transfer(client, tok, tk["id"], t.buyer["email"]), 404, "not_found")  # holder's own
            assert_error(post_transfer(client, tok, tk["id"], "not-an-email"), 404, "not_found")
            assert_error(post_transfer(client, tok, tk["id"], unique_email()), 404, "not_found")
    # The buyer after passing tickets on (one valid, one at the limit), and org A's members.
    for tok in (t.b_tok, t.o_tok, t.s_tok, t.z_tok):
        for tk in (t.t_moved, t.t_limit):
            assert_error(get_ticket(client, tok, tk["id"]), 404, "not_found")
            assert_error(_send(client, "POST", ticket_url(tk["id"], "/transfer"), token=tok, raw=BAD_JSON),
                         404, "not_found")
            assert_error(post_transfer(client, tok, tk["id"], t.friend["email"]), 404, "not_found")  # would be 400
            assert_error(post_transfer(client, tok, tk["id"], unique_email()), 404, "not_found")      # would be 409
    # Malformed and unknown ids: 404 for any caller, even with a broken body.
    for tok in (t.b_tok, t.o_tok):
        for bad in ("not-an-id", random_id(), "0", t.t_ok["code"], t.order_id, t.tt["id"]):
            assert_error(get_ticket(client, tok, bad), 404, "not_found")
            assert_error(_send(client, "POST", ticket_url(bad, "/transfer"), token=tok, raw=BAD_JSON),
                         404, "not_found")
            assert_error(post_transfer(client, tok, bad, body={}), 404, "not_found")

    # 3. No 403 exists here: holders with problems get the 400 or 409 directly.
    # 4. 400 before 409 for the holder, in every 409 state.
    for tok, tk in ((t.b_tok, t.t_void), (t.b_tok, t.t_in), (t.b_tok, t.t_late), (t.f_tok, t.t_limit)):
        path = ticket_url(tk["id"], "/transfer")
        own = t.buyer["email"] if tok == t.b_tok else t.friend["email"]
        assert_error(_send(client, "POST", path, token=tok, raw=BAD_JSON), 400, "validation_error")
        assert_error(_send(client, "POST", path, token=tok), 400, "validation_error")
        assert_error(post_transfer(client, tok, tk["id"], body={}), 400, "validation_error")
        assert_error(post_transfer(client, tok, tk["id"], body={"to_email": unique_email(), "x": 1}), 400,
                     "validation_error")
        assert_error(post_transfer(client, tok, tk["id"], "not-an-email"), 400, "validation_error")
        assert_error(post_transfer(client, tok, tk["id"], own.upper()), 400, "validation_error")

    # 5. 409 last, each with its own code.
    assert_error(post_transfer(client, t.b_tok, t.t_void["id"], unique_email()), 409, "ticket_void")
    assert_error(post_transfer(client, t.b_tok, t.t_in["id"], unique_email()), 409, "ticket_checked_in")
    assert_error(post_transfer(client, t.b_tok, t.t_late["id"], unique_email()), 409, "transfer_closed")
    assert_error(post_transfer(client, t.f_tok, t.t_limit["id"], unique_email()), 409, "transfer_limit_reached")
    # The same requests from callers further up the order get the earlier code.
    assert_error(post_transfer(client, t.o_tok, t.t_void["id"], unique_email()), 404, "not_found")
    assert_error(post_transfer(client, None, t.t_void["id"], unique_email()), 401, "unauthenticated")

    # None of the failing requests changed anything.
    assert t.holder_views(client) == before

    # And the holder of the valid ticket can still transfer it.
    moved = transfer_ticket(client, t.b_tok, t.t_ok["id"], unique_email("ok"))
    assert moved["transfer_count"] == 1


# --------------------------------------------------------------------------
# R6
# --------------------------------------------------------------------------

def test_cross_tenant_404_matrix_transfer(client):
    t = TicketTenant(client)
    before = t.holder_views(client)

    unknown_get = get_ticket(client, t.x_tok, random_id())
    unknown_post = post_transfer(client, t.x_tok, random_id(), unique_email())
    for r in (unknown_get, unknown_post):
        assert_error(r, 404, "not_found")

    def same_404(tok, ticket_id):
        r = get_ticket(client, tok, ticket_id)
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_get.json(), r.text
        r = post_transfer(client, tok, ticket_id, unique_email())
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_post.json(), r.text

    # 1. Org B's owner, staff and buyer on org A's tickets: 404, the same as unknown.
    for tok in (t.x_tok, t.xs_tok, t.b2_tok):
        for tk in (t.t_ok, t.t_moved, t.t_void, t.t_in, t.t_limit, t.t_late):
            same_404(tok, tk["id"])
    # 2. Org A's owner, staff, buyer and friend on org B's ticket: 404, the same as unknown.
    for tok in (t.o_tok, t.s_tok, t.b_tok, t.f_tok):
        same_404(tok, t.t_b["id"])
    # 3. Holder-only inside the tenant too: org A's owner and staff on org A's tickets, the
    #    buyer on tickets passed on, the friend on the buyer's tickets.
    for tok in (t.o_tok, t.s_tok):
        for tk in (t.t_ok, t.t_moved, t.t_in):
            same_404(tok, tk["id"])
    for tk in (t.t_moved, t.t_limit):
        same_404(t.b_tok, tk["id"])
    for tk in (t.t_ok, t.t_in):
        same_404(t.f_tok, tk["id"])
    # Ids of other resources are not tickets.
    for other in (t.order_id, t.eid, t.tt["id"], t.oid, t.buyer["id"], t.pb["order"]["id"], t.bid):
        same_404(t.b_tok, other)
        same_404(t.b2_tok, other)

    # 4. Codes stay inside their tenant: org B can't check in org A's current codes (the
    #    friend's transferred ticket, the buyer's valid one), at either org's event.
    for code in (t.t_moved["code"], t.t_ok["code"]):
        for tok in (t.x_tok, t.xs_tok):
            assert_error(check_in(client, tok, t.bid, t.ev_b["id"], code), 404, "not_found")
            assert_error(check_in(client, tok, t.oid, t.eid, code), 404, "not_found")
    for tok in (t.o_tok, t.s_tok):
        assert_error(check_in(client, tok, t.oid, t.eid, t.t_b["code"]), 404, "not_found")

    # 5. Each holder lists only their own tickets.
    assert [x["id"] for x in list_me_tickets(client, t.b2_tok)] == [t.t_b["id"]]
    assert [x["id"] for x in list_me_tickets(client, t.f_tok)] == [t.t_moved["id"], t.t_limit["id"]]
    assert [x["id"] for x in list_me_tickets(client, t.b_tok)] == \
        [t.t_ok["id"], t.t_void["id"], t.t_in["id"], t.t_late["id"]]
    for tok in (t.x_tok, t.xs_tok, t.o_tok, t.s_tok, t.z_tok):
        assert list_me_tickets(client, tok) == []

    # A transfer inside org B doesn't open anything in org A.
    moved_b = transfer_ticket(client, t.b2_tok, t.t_b["id"], t.friend["email"])
    assert fetch_ticket(client, t.f_tok, t.t_b["id"]) == moved_b
    same_404(t.b2_tok, t.t_b["id"])
    same_404(t.x_tok, t.t_moved["id"])

    # Org A's data is unchanged by everything above (org B's ticket has moved on purpose).
    views, orders, _ = before
    a_views = {tok: [fetch_ticket(client, tok, x["id"]) for x in ts]
               for tok, ts in ((t.b_tok, [t.t_ok, t.t_void, t.t_in, t.t_late]),
                               (t.f_tok, [t.t_moved, t.t_limit]))}
    assert a_views == {tok: views[tok] for tok in (t.b_tok, t.f_tok)}
    assert get_order(client, t.o_tok, t.order_id).json() == orders[0]
