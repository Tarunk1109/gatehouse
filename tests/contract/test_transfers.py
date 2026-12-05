"""Ticket transfers contract (Addendum B section 4, slice PB3): TR1-TR6 and TR8.

TR7 (races) is in tests/concurrency/test_transfer_concurrency.py; R5/R6 for the two
ticket routes are in tests/security/test_transfer_security.py.

Shapes and rules follow DECISIONS 106-114:
- `POST /api/tickets/{id}/transfer` and `GET /api/tickets/{id}` return `200 {ticket}`;
  ticket objects gain `transfer_count` (0 until transferred, DECISIONS 108).
- Holder-only: anyone whose email isn't the ticket's `holder_email` gets 404, org owners
  and staff included, and the buyer once the ticket is passed on (DECISIONS 106).
- Check order: 401 > not the holder 404 > body 400 > ticket_void > ticket_checked_in >
  transfer_closed > transfer_limit_reached (DECISIONS 107).
- `to_email` is trimmed and lowercased; `holder_name` becomes null, whether or not
  the recipient has an account, so a transfer never reveals that (DECISIONS 107, 108).
- The buyer's `GET /orders/{id}` and `GET /me/orders` omit the `code` key on tickets
  someone else holds; `/me/orders` items carry `tickets` (DECISIONS 110, 111).

Note (TR3): a ticket of a started event can't be bought (sales_closed), and CSV import
(comp tickets) is a P4 route, so the transfer_closed case buys a ticket before the start
and then moves the event's UTC start into the past in the DB (backdate_event_start).
The event being "started" is confirmed through the API: a new order gets sales_closed.
Note (TR3): a cancelled event voids every ticket, so a transfer there is ticket_void,
not transfer_closed (ticket_void is checked first, DECISIONS 107).
Note (TR4): transferring back to an earlier holder is allowed (it only has to differ
from the current holder) and still counts towards the limit of 3.
Note (TR6): a buyer who is also staff of the org still sees codes of tickets they passed
on, since org owners and staff may see codes (spec "Who sees the code", DECISIONS 110).
Note (TR6): the holder of a transferred ticket is not the order's buyer, so the buyer's
order is 404 to them (spec permissions: buyer or org member only).
Note: the `ticket.transferred` webhook can't be observed until the webhook routes exist
(P4); it is not tested here.
"""

from __future__ import annotations

from conftest import (
    assert_error,
    assert_json,
    assert_me_order_shape,
    assert_order_shape,
    assert_refund_shape,
    assert_ticket_body,
    assert_ticket_shape,
    auth,
    backdate_event_start,
    cancel_event,
    check_in,
    create_order,
    db_ticket_count,
    fetch_ticket,
    get_order,
    get_ticket,
    ledger_rows,
    lines,
    list_me_orders,
    list_me_tickets,
    login_token,
    new_member,
    owner_with_org,
    paid_order,
    pay_order,
    post_order,
    post_refund,
    post_transfer,
    public_remaining,
    random_id,
    refund_tickets,
    register_user,
    sale_event,
    strip_me_order,
    transfer_ticket,
    unique_email,
)

# Fields a transfer may change; everything else on the ticket stays as it was.
CHANGING = {"holder_email", "holder_name", "code", "transfer_count"}


def _moved_to(user: dict) -> dict:
    """The holder after a transfer: the recipient's email, never their account name."""
    return {"email": user["email"], "name": None}


PRICE, FEE, BPS = 2000, 150, 1300
TAX = 280           # (2000 + 150) * 1300 / 10000 = 279.5, halves up
TOTAL_PER_TICKET = PRICE + FEE + TAX


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

class Shop:
    """An org (owner + staff) with a published, taxed event: GA (price + fee) and Free."""

    def __init__(self, client):
        self.owner, self.o_tok, self.org = owner_with_org(client)
        self.oid = self.org["id"]
        self.staff, self.s_tok = new_member(client, self.o_tok, self.oid, "staff")
        self.ev, (self.tt, self.free) = sale_event(client, self.o_tok, self.oid, [
            {"name": "GA", "price_cents": PRICE, "fee_cents": FEE, "quantity": 100, "max_per_order": 20},
            {"name": "Free", "price_cents": 0, "quantity": 100, "max_per_order": 20},
        ], tax_rate_bps=BPS)
        self.eid = self.ev["id"]
        self.buyer, self.b_tok = register_user(client, name="Bob Buyer")

    def buy(self, client, n: int, tok: str | None = None) -> dict:
        """A paid order of n GA tickets; returns the pay body {order, tickets}."""
        return paid_order(client, tok or self.b_tok, self.eid, lines((self.tt, n)))


def _without(d: dict, keys) -> dict:
    return {k: v for k, v in d.items() if k not in set(keys)}


def _same_except(a: dict, b: dict, keys=CHANGING) -> None:
    assert _without(a, keys) == _without(b, keys), (a, b)


def _order_body(client, tok, order_id) -> dict:
    r = get_order(client, tok, order_id)
    assert r.status_code == 200, f"GET order: {r.status_code} {r.text}"
    assert_json(r)
    body = r.json()
    assert isinstance(body, dict) and set(body.keys()) == {"order", "tickets"}, body
    return body


def _hidden(ticket: dict) -> dict:
    """The buyer's view of a ticket someone else holds: the same object without `code`."""
    return _without(ticket, {"code"})


def _not_found(resp) -> None:
    assert_error(resp, 404, "not_found")


# --------------------------------------------------------------------------
# TR1
# --------------------------------------------------------------------------

def test_transfer_basic(client):
    s = Shop(client)
    p = s.buy(client, 2)
    order_id = p["order"]["id"]
    t1, t2 = p["tickets"]
    for t in (t1, t2):
        assert_ticket_shape(t, order_id=order_id, holder=s.buyer)
        assert t["transfer_count"] == 0, t
        assert (t["price_paid_cents"], t["fee_cents"], t["tax_cents"]) == (PRICE, FEE, TAX), t
    ledger_before = ledger_rows(order_id)
    assert ledger_before == [("payment", 2 * TOTAL_PER_TICKET)]
    remaining_before = public_remaining(client, s.eid)
    owner_before = _order_body(client, s.o_tok, order_id)

    # The recipient's address is sent in another case: it is stored normalized.
    friend, f_tok = register_user(client, email=unique_email("friend"), name="Fran Friend")
    moved = assert_ticket_body(post_transfer(client, s.b_tok, t1["id"], friend["email"].upper()))
    assert_ticket_shape(moved, order_id=order_id, holder=_moved_to(friend))
    assert moved["holder_email"] == friend["email"] == friend["email"].lower()
    assert moved["code"] != t1["code"]
    assert moved["transfer_count"] == 1
    assert moved["status"] == "valid" and moved["checked_in_at"] is None and moved["refunded_cents"] is None
    # Same id, order, event, ticket type, prices and creation time.
    _same_except(moved, t1)
    assert (moved["id"], moved["order_id"], moved["price_cents"], moved["price_paid_cents"],
            moved["fee_cents"], moved["tax_cents"]) == (t1["id"], order_id, PRICE, PRICE, FEE, TAX)

    # The new holder sees it on both holder routes; the previous holder no longer does.
    assert fetch_ticket(client, f_tok, t1["id"]) == moved
    assert list_me_tickets(client, f_tok) == [moved]
    _not_found(get_ticket(client, s.b_tok, t1["id"]))
    assert list_me_tickets(client, s.b_tok) == [t2]
    # The other ticket of the order is untouched.
    assert fetch_ticket(client, s.b_tok, t2["id"]) == t2

    # Second hop, to an address with no account, sent with spaces and upper case.
    newbie = unique_email("newbie")
    moved2 = transfer_ticket(client, f_tok, t1["id"], f"  {newbie.upper()}  ")
    assert_ticket_shape(moved2, order_id=order_id, holder={"email": newbie, "name": None})
    assert moved2["code"] not in (t1["code"], moved["code"])
    assert moved2["transfer_count"] == 2
    _same_except(moved2, t1)
    _not_found(get_ticket(client, f_tok, t1["id"]))
    assert list_me_tickets(client, f_tok) == []

    # The recipient needed no account: once they register, the ticket is theirs.
    _, n_tok = register_user(client, email=newbie)
    got = fetch_ticket(client, n_tok, t1["id"])
    assert _without(got, {"holder_name"}) == _without(moved2, {"holder_name"})
    assert [t["id"] for t in list_me_tickets(client, n_tok)] == [t1["id"]]

    # Money, inventory and the order are unchanged; the org sees the current holder and code.
    assert ledger_rows(order_id) == ledger_before
    assert public_remaining(client, s.eid) == remaining_before
    assert db_ticket_count(order_id) == 2
    owner_after = _order_body(client, s.o_tok, order_id)
    assert owner_after["order"] == owner_before["order"]
    assert [t["id"] for t in owner_after["tickets"]] == [t1["id"], t2["id"]]
    o1, o2 = owner_after["tickets"]
    assert_ticket_shape(o1, order_id=order_id)
    assert o1["code"] == moved2["code"] and o1["holder_email"] == newbie and o1["transfer_count"] == 2
    _same_except(o1, t1)
    assert o2 == t2

    # A ticket from a free order transfers the same way and keeps its zero prices.
    f = create_order(client, s.b_tok, s.eid, lines((s.free, 1)))
    assert f["order"]["status"] == "paid"
    (ft,) = f["tickets"]
    fm = transfer_ticket(client, s.b_tok, ft["id"], friend["email"])
    assert_ticket_shape(fm, order_id=f["order"]["id"], holder=_moved_to(friend))
    assert fm["transfer_count"] == 1 and fm["code"] != ft["code"]
    assert (fm["price_paid_cents"], fm["fee_cents"], fm["tax_cents"]) == (0, 0, 0)
    _same_except(fm, ft)
    assert list_me_tickets(client, f_tok) == [fm]


# --------------------------------------------------------------------------
# TR2
# --------------------------------------------------------------------------

def test_transfer_holder_only(client):
    s = Shop(client)
    p = s.buy(client, 2)
    order_id = p["order"]["id"]
    t1, t2 = p["tickets"]
    other, x_tok = register_user(client)
    _, y_tok, _ = owner_with_org(client)
    friend, f_tok = register_user(client)

    unknown_get = get_ticket(client, s.b_tok, random_id())
    _not_found(unknown_get)
    unknown_post = post_transfer(client, s.b_tok, random_id(), friend["email"])
    _not_found(unknown_post)

    # No or bad credentials: 401 on both routes, whatever the id.
    for tid in (t1["id"], random_id(), "not-an-id"):
        for headers in ({}, {"Authorization": "Bearer junk"}, {"Authorization": f"Basic {s.b_tok}"}):
            assert_error(client.get(f"/api/tickets/{tid}", headers=headers), 401, "unauthenticated")
            assert_error(client.post(f"/api/tickets/{tid}/transfer", json={"to_email": friend["email"]},
                                     headers=headers), 401, "unauthenticated")

    # The holder (the buyer, for now) sees the ticket.
    assert fetch_ticket(client, s.b_tok, t1["id"]) == t1

    # Everyone else: 404 with the same body as an unknown ticket. That includes the org's
    # owner and staff (they use check-in and attendees) and another org's owner.
    for tok in (x_tok, s.o_tok, s.s_tok, y_tok, f_tok):
        r = get_ticket(client, tok, t1["id"])
        _not_found(r)
        assert r.json() == unknown_get.json()
        r = post_transfer(client, tok, t1["id"], unique_email("x"))
        _not_found(r)
        assert r.json() == unknown_post.json()
        _not_found(post_transfer(client, tok, t1["id"], s.buyer["email"]))

    # Malformed or unknown ids, and ids of other resources, are 404 for the holder too.
    for bad in ("not-an-id", random_id(), "12345", order_id, s.tt["id"], s.eid, s.oid, s.buyer["id"], t1["code"]):
        _not_found(get_ticket(client, s.b_tok, bad))
        _not_found(post_transfer(client, s.b_tok, bad, friend["email"]))

    # None of that changed the ticket.
    assert fetch_ticket(client, s.b_tok, t1["id"]) == t1

    # Once passed on, the buyer is no longer the holder: 404 on both routes.
    moved = transfer_ticket(client, s.b_tok, t1["id"], friend["email"])
    for tok in (s.b_tok, x_tok, s.o_tok, s.s_tok, y_tok):
        r = get_ticket(client, tok, t1["id"])
        _not_found(r)
        assert r.json() == unknown_get.json()
        r = post_transfer(client, tok, t1["id"], unique_email("back"))
        _not_found(r)
        assert r.json() == unknown_post.json()
    _not_found(post_transfer(client, s.b_tok, t1["id"], s.buyer["email"]))      # taking it back
    assert fetch_ticket(client, f_tok, t1["id"]) == moved
    # The buyer still holds the other ticket and still sees their order.
    assert fetch_ticket(client, s.b_tok, t2["id"]) == t2
    assert _order_body(client, s.b_tok, order_id)["order"]["id"] == order_id

    # The holder rule is about the email, not the role: an owner holding a ticket sees it,
    # and after passing it to their staff member, the owner gets 404 and the staff 200.
    po = s.buy(client, 1, tok=s.o_tok)
    (ot,) = po["tickets"]
    assert fetch_ticket(client, s.o_tok, ot["id"]) == ot
    om = transfer_ticket(client, s.o_tok, ot["id"], s.staff["email"])
    assert_ticket_shape(om, order_id=po["order"]["id"], holder=_moved_to(s.staff))
    _not_found(get_ticket(client, s.o_tok, ot["id"]))
    _not_found(post_transfer(client, s.o_tok, ot["id"], unique_email()))
    assert fetch_ticket(client, s.s_tok, ot["id"]) == om

    # Emails match ignoring case: a user registered with an upper-case address is the holder
    # of a ticket sent to the lower-case one.
    shouty_email = unique_email("SHOUTY").upper()
    shouty, sh_tok = register_user(client, email=shouty_email)
    sm = transfer_ticket(client, s.b_tok, t2["id"], shouty_email.lower())
    assert sm["holder_email"] == shouty_email.lower()
    assert fetch_ticket(client, sh_tok, t2["id"]) == sm
    assert fetch_ticket(client, login_token(client, shouty_email.lower()), t2["id"]) == sm


# --------------------------------------------------------------------------
# TR3
# --------------------------------------------------------------------------

def test_transfer_errors(client):
    s = Shop(client)
    p = s.buy(client, 3)
    order_id = p["order"]["id"]
    t_ok, t_void, t_in = p["tickets"]
    friend = unique_email("friend")
    me = s.buyer["email"]

    # 400: to_email is not a valid email. Messages never echo the input.
    bad_emails = [
        "", "   ", "plainaddress", "no-at-sign.example.com", "a@", "@example.com", "a@example",
        "two words@example.com", "a@exa mple.com", "a@@example.com", "nul\x00byte@example.com",
        "x" * 250 + "@example.com",
    ]
    for e in bad_emails:
        msg = assert_error(post_transfer(client, s.b_tok, t_ok["id"], e), 400, "validation_error")
        if len(e.strip()) > 3 and "\x00" not in e:
            assert e not in msg, msg
    # 400: the current holder's own address, ignoring case and surrounding spaces.
    for e in (me, me.upper(), me.capitalize(), f"  {me}  ", f"\t{me.upper()}\n"):
        assert_error(post_transfer(client, s.b_tok, t_ok["id"], e), 400, "validation_error")
    # 400: missing field, wrong types, extra fields, non-object bodies, broken JSON, no body.
    for body in ({}, {"to_email": None}, {"to_email": 5}, {"to_email": True}, {"to_email": [friend]},
                 {"to_email": {"email": friend}}, {"email": friend}, {"to_email": friend, "extra": 1},
                 {"to_email": friend, "code": "x"}, {"to_email": friend, "holder_email": friend},
                 [friend], [], friend, 42):
        assert_error(post_transfer(client, s.b_tok, t_ok["id"], body=body), 400, "validation_error")
    for raw in (b"null", b'{"to_email": ', b"{}}", b"not json"):
        assert_error(post_transfer(client, s.b_tok, t_ok["id"], raw=raw), 400, "validation_error")
    assert_error(post_transfer(client, s.b_tok, t_ok["id"]), 400, "validation_error")
    # None of that moved the ticket.
    assert fetch_ticket(client, s.b_tok, t_ok["id"]) == t_ok

    # 409 ticket_void: a refunded ticket. 400 still comes first.
    refund_tickets(client, s.o_tok, s.oid, order_id, [t_void])
    assert_error(post_transfer(client, s.b_tok, t_void["id"], friend), 409, "ticket_void")
    assert_error(post_transfer(client, s.b_tok, t_void["id"], me), 400, "validation_error")
    assert_error(post_transfer(client, s.b_tok, t_void["id"], body={}), 400, "validation_error")
    v = fetch_ticket(client, s.b_tok, t_void["id"])
    assert v["status"] == "void" and v["transfer_count"] == 0 and v["holder_email"] == me
    _same_except(v, t_void, {"status", "refunded_cents"})

    # 409 ticket_checked_in: a checked-in ticket. 400 still comes first.
    r = check_in(client, s.s_tok, s.oid, s.eid, t_in["code"])
    assert r.status_code == 200, r.text
    assert_error(post_transfer(client, s.b_tok, t_in["id"], friend), 409, "ticket_checked_in")
    assert_error(post_transfer(client, s.b_tok, t_in["id"], me.upper()), 400, "validation_error")
    c = fetch_ticket(client, s.b_tok, t_in["id"])
    assert c["status"] == "checked_in" and c["transfer_count"] == 0 and c["code"] == t_in["code"]

    # 409 transfer_closed: the event has started.
    ev2, (tt2,) = sale_event(client, s.o_tok, s.oid, [{"name": "Early", "price_cents": 500, "quantity": 10}])
    p2 = paid_order(client, s.b_tok, ev2["id"], lines((tt2, 3)))
    a, b, c = p2["tickets"]
    assert check_in(client, s.o_tok, s.oid, ev2["id"], b["code"]).status_code == 200
    refund_tickets(client, s.o_tok, s.oid, p2["order"]["id"], [c])
    backdate_event_start(ev2["id"])
    assert_error(post_order(client, s.b_tok, ev2["id"], lines((tt2, 1))), 409, "sales_closed")  # started
    assert_error(post_transfer(client, s.b_tok, a["id"], friend), 409, "transfer_closed")
    assert_error(post_transfer(client, s.b_tok, a["id"], friend.upper()), 409, "transfer_closed")
    # ...after 404 and 400, and after ticket_void / ticket_checked_in.
    _not_found(post_transfer(client, s.o_tok, a["id"], friend))
    assert_error(post_transfer(client, s.b_tok, a["id"], me), 400, "validation_error")
    assert_error(post_transfer(client, s.b_tok, b["id"], friend), 409, "ticket_checked_in")
    assert_error(post_transfer(client, s.b_tok, c["id"], friend), 409, "ticket_void")
    assert fetch_ticket(client, s.b_tok, a["id"]) == a

    # A cancelled event: every ticket is void (checked-in ones too), so ticket_void.
    ev3, (tt3,) = sale_event(client, s.o_tok, s.oid, [{"name": "Doomed", "price_cents": 700, "quantity": 10}])
    p3 = paid_order(client, s.b_tok, ev3["id"], lines((tt3, 2)))
    d1, d2 = p3["tickets"]
    assert check_in(client, s.s_tok, s.oid, ev3["id"], d2["code"]).status_code == 200
    assert cancel_event(client, s.o_tok, s.oid, ev3["id"]).status_code == 200
    for t in (d1, d2):
        assert_error(post_transfer(client, s.b_tok, t["id"], friend), 409, "ticket_void")
        got = fetch_ticket(client, s.b_tok, t["id"])
        assert got["status"] == "void" and got["transfer_count"] == 0 and got["holder_email"] == me

    # The good ticket is still transferable after all of the above.
    moved = transfer_ticket(client, s.b_tok, t_ok["id"], friend)
    assert moved["holder_email"] == friend and moved["transfer_count"] == 1


# --------------------------------------------------------------------------
# TR4
# --------------------------------------------------------------------------

def test_transfer_limit(client):
    s = Shop(client)
    p = s.buy(client, 2)
    order_id = p["order"]["id"]
    t, t2 = p["tickets"]

    # A -> B -> C -> D: three transfers, each made by the current holder after logging in.
    bea, _ = register_user(client, name="Bea")
    c_email, d_email, e_email = unique_email("c"), unique_email("d"), unique_email("e")
    codes = [t["code"]]

    m1 = transfer_ticket(client, s.b_tok, t["id"], bea["email"])
    assert_ticket_shape(m1, order_id=order_id, holder=_moved_to(bea))
    assert m1["transfer_count"] == 1
    codes.append(m1["code"])
    b_tok = login_token(client, bea["email"])

    m2 = transfer_ticket(client, b_tok, t["id"], c_email)
    assert_ticket_shape(m2, order_id=order_id, holder={"email": c_email, "name": None})
    assert m2["transfer_count"] == 2
    codes.append(m2["code"])
    register_user(client, email=c_email)
    c_tok = login_token(client, c_email)
    assert fetch_ticket(client, c_tok, t["id"])["code"] == m2["code"]

    m3 = transfer_ticket(client, c_tok, t["id"], d_email)
    assert m3["transfer_count"] == 3 and m3["holder_email"] == d_email
    codes.append(m3["code"])
    register_user(client, email=d_email)
    d_tok = login_token(client, d_email)
    assert fetch_ticket(client, d_tok, t["id"])["code"] == m3["code"]
    assert len(set(codes)) == 4, codes
    for m in (m1, m2, m3):
        _same_except(m, t)

    # The fourth attempt: 409 transfer_limit_reached, to anyone.
    for to in (e_email, s.buyer["email"], bea["email"]):
        assert_error(post_transfer(client, d_tok, t["id"], to), 409, "transfer_limit_reached")
    # 400 still comes first, and earlier holders get 404.
    assert_error(post_transfer(client, d_tok, t["id"], d_email), 400, "validation_error")
    assert_error(post_transfer(client, d_tok, t["id"], body={}), 400, "validation_error")
    for tok in (s.b_tok, b_tok, c_tok):
        _not_found(get_ticket(client, tok, t["id"]))
        _not_found(post_transfer(client, tok, t["id"], e_email))
    # Nothing changed: D still holds it with the same code.
    final = fetch_ticket(client, d_tok, t["id"])
    assert final["code"] == m3["code"] and final["transfer_count"] == 3 and final["holder_email"] == d_email
    assert [x["id"] for x in list_me_tickets(client, d_tok)] == [t["id"]]

    # Only the current code works at the door; checked_in comes before the limit.
    for old in codes[:-1]:
        _not_found(check_in(client, s.s_tok, s.oid, s.eid, old))
    r = check_in(client, s.s_tok, s.oid, s.eid, m3["code"])
    assert r.status_code == 200 and r.json()["ticket"]["holder_email"] == d_email, r.text
    assert_error(post_transfer(client, d_tok, t["id"], e_email), 409, "ticket_checked_in")

    # Passing a ticket back to an earlier holder is allowed and counts: buyer -> Bea ->
    # buyer -> Bea is three transfers. Once refunded, ticket_void comes before the limit.
    n1 = transfer_ticket(client, s.b_tok, t2["id"], bea["email"])
    n2 = transfer_ticket(client, b_tok, t2["id"], s.buyer["email"])
    assert_ticket_shape(n2, order_id=order_id, holder=_moved_to(s.buyer))
    n3 = transfer_ticket(client, s.b_tok, t2["id"], bea["email"])
    assert [n["transfer_count"] for n in (n1, n2, n3)] == [1, 2, 3]
    assert len({t2["code"], n1["code"], n2["code"], n3["code"]}) == 4
    assert_error(post_transfer(client, b_tok, t2["id"], s.buyer["email"]), 409, "transfer_limit_reached")
    refund_tickets(client, s.o_tok, s.oid, order_id, [t2])
    assert_error(post_transfer(client, b_tok, t2["id"], s.buyer["email"]), 409, "ticket_void")


# --------------------------------------------------------------------------
# TR5
# --------------------------------------------------------------------------

def test_transfer_old_code_dead(client):
    s = Shop(client)
    p = s.buy(client, 3)
    t1, t2, t3 = p["tickets"]
    friend, f_tok = register_user(client, name="Fran")
    pal, pal_tok = register_user(client, name="Pal")

    assert list_me_tickets(client, s.b_tok) == [t1, t2, t3]
    moved = transfer_ticket(client, s.b_tok, t1["id"], friend["email"])

    # The old code stops working at once: 404 like an unknown code, for owner and staff.
    for tok in (s.s_tok, s.o_tok):
        unknown = check_in(client, tok, s.oid, s.eid, "no-such-code-" + "x" * 30)
        _not_found(unknown)
        r = check_in(client, tok, s.oid, s.eid, t1["code"])
        _not_found(r)
        assert r.json() == unknown.json()
    assert fetch_ticket(client, f_tok, t1["id"]) == moved               # still valid

    # /me/tickets moved with it.
    assert list_me_tickets(client, s.b_tok) == [t2, t3]
    assert list_me_tickets(client, f_tok) == [moved]

    # The new code checks in fine, once.
    r = check_in(client, s.s_tok, s.oid, s.eid, moved["code"])
    ticket = assert_ticket_body(r)
    assert ticket["id"] == t1["id"] and ticket["code"] == moved["code"]
    assert ticket["status"] == "checked_in" and ticket["checked_in_at"] is not None
    assert ticket["holder_email"] == friend["email"] and ticket["transfer_count"] == 1
    _same_except(ticket, moved, {"status", "checked_in_at"})
    assert_error(check_in(client, s.o_tok, s.oid, s.eid, moved["code"]), 409, "already_checked_in")
    _not_found(check_in(client, s.o_tok, s.oid, s.eid, t1["code"]))
    assert list_me_tickets(client, f_tok) == [ticket]

    # Two hops: both earlier codes are dead, only the latest works.
    a = transfer_ticket(client, s.b_tok, t2["id"], friend["email"])
    b = transfer_ticket(client, f_tok, t2["id"], pal["email"])
    assert list_me_tickets(client, s.b_tok) == [t3]
    assert [t["id"] for t in list_me_tickets(client, f_tok)] == [t1["id"]]
    assert list_me_tickets(client, pal_tok) == [b]
    for old in (t2["code"], a["code"]):
        _not_found(check_in(client, s.s_tok, s.oid, s.eid, old))
    r = check_in(client, s.s_tok, s.oid, s.eid, b["code"])
    assert r.status_code == 200 and r.json()["ticket"]["holder_email"] == pal["email"], r.text

    # The untransferred ticket's code is unaffected.
    r = check_in(client, s.s_tok, s.oid, s.eid, t3["code"])
    assert r.status_code == 200 and r.json()["ticket"]["id"] == t3["id"], r.text


# --------------------------------------------------------------------------
# TR6
# --------------------------------------------------------------------------

def test_transfer_code_hidden(client):
    s = Shop(client)
    p = s.buy(client, 3)
    order_id = p["order"]["id"]
    t1, t2, t3 = p["tickets"]
    friend, f_tok = register_user(client, name="Fran")
    stranger = unique_email("stranger")
    m1 = transfer_ticket(client, s.b_tok, t1["id"], friend["email"])
    m2 = transfer_ticket(client, s.b_tok, t2["id"], stranger)

    # The buyer still sees every ticket of the order, but no code on the ones held by others.
    r = get_order(client, s.b_tok, order_id)
    body = _order_body(client, s.b_tok, order_id)
    assert_order_shape(body["order"], status="paid", user_id=s.buyer["id"])
    assert body["order"] == p["order"]
    assert [t["id"] for t in body["tickets"]] == [t1["id"], t2["id"], t3["id"]]
    v1, v2, v3 = body["tickets"]
    assert_ticket_shape(v1, order_id=order_id, code_hidden=True)
    assert_ticket_shape(v2, order_id=order_id, code_hidden=True)
    assert_ticket_shape(v3, order_id=order_id, code_hidden=False)
    assert "code" not in v1 and "code" not in v2
    assert v1 == _hidden(m1) and v1["holder_email"] == friend["email"] and v1["transfer_count"] == 1
    assert v2 == _hidden(m2) and v2["holder_email"] == stranger
    assert v3 == t3
    for code in (m1["code"], m2["code"], t1["code"], t2["code"]):
        assert code not in r.text

    # The org's owner and staff see every ticket with its current code.
    for tok in (s.o_tok, s.s_tok):
        ob = _order_body(client, tok, order_id)
        assert ob["order"] == p["order"]
        assert ob["tickets"] == [m1, m2, t3]
        for t in ob["tickets"]:
            assert_ticket_shape(t, order_id=order_id)

    # The new holder sees the code on the holder route, but the buyer's order isn't theirs.
    assert fetch_ticket(client, f_tok, t1["id"]) == m1
    _not_found(get_order(client, f_tok, order_id))
    assert list_me_tickets(client, s.b_tok) == [t3]

    # Passed back to the buyer, the ticket shows its (new) code to the buyer again.
    back = transfer_ticket(client, f_tok, t1["id"], s.buyer["email"])
    assert_ticket_shape(back, order_id=order_id, holder=_moved_to(s.buyer))
    assert back["code"] not in (t1["code"], m1["code"]) and back["transfer_count"] == 2
    body = _order_body(client, s.b_tok, order_id)
    assert body["tickets"] == [back, _hidden(m2), t3]
    assert_ticket_shape(body["tickets"][0], order_id=order_id, code_hidden=False)

    # A buyer who is staff of the org still sees the code of a ticket they passed on.
    ps = s.buy(client, 1, tok=s.s_tok)
    sm = transfer_ticket(client, s.s_tok, ps["tickets"][0]["id"], friend["email"])
    assert _order_body(client, s.s_tok, ps["order"]["id"])["tickets"] == [sm]


def test_me_orders_code_hidden(client):
    s = Shop(client)
    paid = s.buy(client, 2)
    t1, t2 = paid["tickets"]
    pending = create_order(client, s.b_tok, s.eid, lines((s.tt, 1)))
    assert pending["order"]["status"] == "pending" and pending["tickets"] == []
    free = create_order(client, s.b_tok, s.eid, lines((s.free, 1)))
    (f1,) = free["tickets"]
    friend, f_tok = register_user(client)
    stranger = unique_email("stranger")
    m1 = transfer_ticket(client, s.b_tok, t1["id"], friend["email"])
    mf = transfer_ticket(client, s.b_tok, f1["id"], stranger)
    order_ids = [paid["order"]["id"], pending["order"]["id"], free["order"]["id"]]

    # Items are order objects plus `tickets`, oldest first.
    raw = client.get("/api/me/orders", params={"limit": 100}, headers=auth(s.b_tok))
    assert raw.status_code == 200, raw.text
    items = list_me_orders(client, s.b_tok, with_tickets=True)
    assert [i["id"] for i in items] == order_ids
    for i in items:
        assert_me_order_shape(i, user_id=s.buyer["id"])
    # Each item matches the buyer's GET /orders/{id}, with the same codes hidden.
    for i in items:
        b = _order_body(client, s.b_tok, i["id"])
        assert strip_me_order(i) == b["order"]
        assert i["tickets"] == b["tickets"]
    it_paid, it_pending, it_free = items
    assert it_paid["tickets"] == [_hidden(m1), t2]
    assert "code" not in it_paid["tickets"][0] and it_paid["tickets"][0]["holder_email"] == friend["email"]
    assert_ticket_shape(it_paid["tickets"][0], order_id=paid["order"]["id"], code_hidden=True)
    assert_ticket_shape(it_paid["tickets"][1], order_id=paid["order"]["id"], code_hidden=False)
    assert it_pending["tickets"] == []
    assert it_free["tickets"] == [_hidden(mf)]
    assert it_free["tickets"][0]["holder_email"] == stranger
    for code in (m1["code"], t1["code"], mf["code"], f1["code"]):
        assert code not in raw.text

    # The new holder doesn't get the buyer's orders; the org owner has no orders of their own.
    assert list_me_orders(client, f_tok) == []
    assert list_me_orders(client, s.o_tok) == []

    # Paying the pending order adds its ticket, with its code (the buyer holds it).
    r = pay_order(client, s.b_tok, pending["order"]["id"])
    assert r.status_code == 200, r.text
    (pt,) = r.json()["tickets"]
    items = list_me_orders(client, s.b_tok, with_tickets=True)
    assert [i["id"] for i in items] == order_ids
    assert items[1]["tickets"] == [pt]
    assert_ticket_shape(items[1]["tickets"][0], order_id=pending["order"]["id"], code_hidden=False)
    assert items[0]["tickets"] == [_hidden(m1), t2]


# --------------------------------------------------------------------------
# TR8
# --------------------------------------------------------------------------

def test_transfer_then_refund(client):
    s = Shop(client)
    p = s.buy(client, 2)
    order_id = p["order"]["id"]
    t1, t2 = p["tickets"]
    friend, f_tok = register_user(client, name="Fran")
    m1 = transfer_ticket(client, s.b_tok, t1["id"], friend["email"])
    remaining = public_remaining(client, s.eid)[s.tt["id"]]

    # The owner refunds the transferred ticket on the buyer's order, as before: price + tax.
    body = refund_tickets(client, s.o_tok, s.oid, order_id, [t1])
    assert_refund_shape(body["refund"], order_id=order_id, amount=PRICE + TAX, ticket_ids=[t1["id"]])
    assert_order_shape(body["order"], status="partially_refunded", user_id=s.buyer["id"])

    # For its new holder the ticket is now void.
    v = fetch_ticket(client, f_tok, t1["id"])
    assert_ticket_shape(v, order_id=order_id, holder=_moved_to(friend))
    assert v["status"] == "void" and v["refunded_cents"] == PRICE + TAX
    assert v["transfer_count"] == 1 and v["holder_email"] == friend["email"]
    _same_except(v, m1, {"status", "refunded_cents"})
    assert list_me_tickets(client, f_tok) == [v]

    # The buyer sees it void, still without its code; the org sees it with the code.
    bb = _order_body(client, s.b_tok, order_id)
    assert bb["order"]["status"] == "partially_refunded"
    assert bb["tickets"] == [_hidden(v), t2]
    assert _order_body(client, s.o_tok, order_id)["tickets"] == [v, t2]

    # The money went back on the buyer's order; the unit went back on sale.
    assert ledger_rows(order_id) == sorted([("payment", 2 * TOTAL_PER_TICKET), ("refund", PRICE + TAX)])
    assert public_remaining(client, s.eid)[s.tt["id"]] == remaining + 1

    # A void ticket can't be passed on, and can't be refunded twice.
    assert_error(post_transfer(client, f_tok, t1["id"], unique_email()), 409, "ticket_void")
    assert_error(post_refund(client, s.o_tok, s.oid, order_id, [t1]), 409, "already_refunded")
    assert fetch_ticket(client, f_tok, t1["id"]) == v

    # A transferred ticket that was checked in can't be refunded, whoever holds it.
    pal = unique_email("pal")
    m2 = transfer_ticket(client, s.b_tok, t2["id"], pal)
    assert check_in(client, s.s_tok, s.oid, s.eid, m2["code"]).status_code == 200
    assert_error(post_refund(client, s.o_tok, s.oid, order_id, [t2]), 409, "ticket_checked_in")
    assert _order_body(client, s.o_tok, order_id)["order"]["status"] == "partially_refunded"

    # Refunding a transferred ticket of a fully transferred order makes the order refunded.
    p2 = s.buy(client, 1)
    (u,) = p2["tickets"]
    mu = transfer_ticket(client, s.b_tok, u["id"], friend["email"])
    body = refund_tickets(client, s.o_tok, s.oid, p2["order"]["id"], [u])
    assert body["order"]["status"] == "refunded"
    vu = fetch_ticket(client, f_tok, u["id"])
    assert vu["status"] == "void" and vu["refunded_cents"] == PRICE + TAX
    _same_except(vu, mu, {"status", "refunded_cents"})
    assert {t["id"]: t["status"] for t in list_me_tickets(client, f_tok)} == {t1["id"]: "void", u["id"]: "void"}
