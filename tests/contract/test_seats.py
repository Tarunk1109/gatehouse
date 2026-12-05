"""Reserved seat contract ST1-ST8, from Addendum B section 3 and PB slice 4."""
import pytest

from conftest import (
    assert_error, auth, backdate_order, cancel_event, cancel_order, check_in,
    create_event, create_order, create_promo, create_ticket_type, get_order, idem_key, join,
    lines, list_me_orders, list_me_tickets, owner_with_org, paid_order, pay_order,
    poll_until, post_order, post_promo_order, post_transfer, public_remaining, publish, random_id,
    reconcile_rows, refund_tickets, register_many, register_user, FUTURE_EVENT,
)
from seat_helpers import seat_line, seat_map, seat_url, seated_type, venue


def test_seated_type_create(client):
    _, owner, org = owner_with_org(client)
    eid = create_event(client, owner, org["id"], **FUTURE_EVENT)["id"]
    tt = seated_type(client, owner, org["id"], eid, ["z9", "A1", "BAL-3"])
    assert tt["seated"] is True and tt["quantity"] == tt["remaining"] == 3
    ga = create_ticket_type(client, owner, org["id"], eid)
    assert ga["seated"] is False
    # Boundary count and label lengths are accepted; label order is retained.
    large = seated_type(client, owner, org["id"], eid, [f"S{i}" for i in range(5000)])
    assert large["quantity"] == large["remaining"] == 5000
    edge = seated_type(client, owner, org["id"], eid, ["-", "0123456789"])
    publish(client, owner, org["id"], eid)
    assert [s["label"] for s in seat_map(client, eid, tt["id"], 1)] == ["z9", "A1", "BAL-3"]
    assert [s["label"] for s in seat_map(client, eid, edge["id"])] == ["-", "0123456789"]
    pub = client.get(f"/api/events/{eid}").json()["ticket_types"]
    assert {t["id"]: t["seated"] for t in pub}[tt["id"]] is True


@pytest.mark.parametrize("fields", [
    {}, {"seats": ["A1"], "quantity": 1}, {"seats": []}, {"seats": None},
    {"seats": "A1"}, {"seats": [1]}, {"seats": [True]}, {"seats": [""]},
    {"seats": ["01234567890"]}, {"seats": ["A 1"]}, {"seats": ["é"]},
    {"seats": ["A_1"]}, {"seats": ["A1\n"]}, {"seats": ["A1\x00"]},
    {"seats": ["A1", "a1"]}, {"seats": [f"S{i}" for i in range(5001)]},
])
def test_seated_type_validation(client, fields):
    _, owner, org = owner_with_org(client)
    eid = create_event(client, owner, org["id"])["id"]
    r = client.post(f"/api/orgs/{org['id']}/events/{eid}/ticket-types",
                    headers=auth(owner), json={"name": "Seats", "price_cents": 100, **fields})
    assert_error(r, 400, "validation_error")


def test_seated_patch_400(client):
    owner, oid, eid, tt = venue(client)
    path = f"/api/orgs/{oid}/events/{eid}/ticket-types/{tt['id']}"
    for fields in ({"quantity": 3}, {"quantity": 4}, {"seats": ["B1"]},
                   {"seats": None}, {"quantity": 3, "name": "Renamed"}):
        assert_error(client.patch(path, headers=auth(owner), json=fields), 400, "validation_error")
    r = client.patch(path, headers=auth(owner), json={"name": "Balcony", "price_cents": 1200,
                                                   "fee_cents": 10, "max_per_order": 2})
    assert r.status_code == 200, r.text
    assert r.json()["ticket_type"]["seated"] is True
    assert [s["label"] for s in seat_map(client, eid, tt["id"])] == ["A1", "a2", "BAL-3"]


def test_seat_map(client):
    owner, oid, eid, tt = venue(client, ["Z3", "a2", "B1", "D9"])
    _, buyer = register_user(client)
    pending = create_order(client, buyer, eid, [seat_line(tt, "a2")])
    paid_order(client, buyer, eid, [seat_line(tt, "b1")])
    expected = [{"label": "Z3", "status": "available"}, {"label": "a2", "status": "held"},
                {"label": "B1", "status": "sold"}, {"label": "D9", "status": "available"}]
    assert seat_map(client, eid, tt["id"], 1) == expected
    assert seat_map(client, eid, tt["id"], 2, {"Authorization": "Bearer invalid"}) == expected
    assert public_remaining(client, eid)[tt["id"]] == 2
    assert cancel_order(client, buyer, pending["order"]["id"]).status_code == 200
    assert seat_map(client, eid, tt["id"])[1]["status"] == "available"


def test_seat_line_validation(client):
    owner, oid, eid, tt = venue(client, ["A1", "A2", "A3", "SS"], max_per_order=2)
    ga = create_ticket_type(client, owner, oid, eid, quantity=10)
    _, buyer = register_user(client)
    invalid = [
        [{"ticket_type_id": tt["id"], "quantity": 1}],
        [{"ticket_type_id": tt["id"]}],
        [{**seat_line(tt, "A1"), "quantity": 1}], [seat_line(ga, "A1")],
        [seat_line(tt, "UNKNOWN")], [seat_line(tt, "A1", "a1")],
        [seat_line(tt, "A1"), seat_line(tt, "a1")],
        [seat_line(tt)], [{"ticket_type_id": tt["id"], "seats": "A1"}],
        [{"ticket_type_id": tt["id"], "seats": [True]}],
        [seat_line(tt, "A1", "A2", "UNKNOWN")],
        # Unicode case expansion must never alias a valid ASCII seat.
        [seat_line(tt, "ß")],
    ]
    for items in invalid:
        assert_error(post_order(client, buyer, eid, items), 400, "validation_error")
    assert_error(post_order(client, buyer, eid, [seat_line(tt, "A1", "A2", "A3")]),
                 400, "max_per_order_exceeded")
    assert_error(post_order(client, buyer, eid, [seat_line(tt, "A1", "A2"), seat_line(tt, "A3")]),
                 400, "max_per_order_exceeded")
    assert all(s["status"] == "available" for s in seat_map(client, eid, tt["id"]))
    body = create_order(client, buyer, eid, [seat_line(tt, "a2"), seat_line(tt, "a1")])
    assert body["order"]["items"][0]["quantity"] == 2
    assert body["order"]["items"][0]["seats"] == ["A1", "A2"]


def test_seat_unavailable_atomic(client):
    owner, oid, eid, tt = venue(client)
    ga = create_ticket_type(client, owner, oid, eid, quantity=1)
    other = seated_type(client, owner, oid, eid, ["X1"])
    _, buyer = register_user(client)
    held = create_order(client, buyer, eid, [seat_line(tt, "A1")])
    paid_order(client, buyer, eid, [seat_line(tt, "a2")])
    before = seat_map(client, eid, tt["id"])
    key = idem_key()
    for unavailable in ("A1", "A2"):
        assert_error(post_order(client, buyer, eid,
                               [seat_line(tt, "BAL-3", unavailable), seat_line(other, "X1"), *lines((ga, 1))],
                               key=key), 409, "seat_unavailable")
        assert seat_map(client, eid, tt["id"]) == before
        assert seat_map(client, eid, other["id"])[0]["status"] == "available"
        assert public_remaining(client, eid)[ga["id"]] == 1
    # A failed seat claim also rolls back the key.
    result = post_order(client, buyer, eid, [seat_line(tt, "BAL-3")], key=key)
    assert result.status_code == 201, result.text
    paid_order(client, buyer, eid, lines((ga, 1)))
    assert_error(post_order(client, buyer, eid, [seat_line(tt, "A1"), *lines((ga, 1))]), 409, "sold_out")
    assert cancel_order(client, buyer, held["order"]["id"]).status_code == 200
    assert reconcile_rows() == []


def test_seat_idempotency_order(client):
    _, _, eid, tt = venue(client)
    _, buyer = register_user(client)
    key = idem_key()
    first = post_order(client, buyer, eid, [seat_line(tt, "a2", "a1")], key=key)
    assert first.status_code == 201, first.text
    for items in ([seat_line(tt, "A1", "A2")], [seat_line(tt, "a1"), seat_line(tt, "A2")]):
        replay = post_order(client, buyer, eid, items, key=key)
        assert replay.status_code == 201 and replay.json() == first.json(), replay.text
    assert_error(post_order(client, buyer, eid, [seat_line(tt, "A1", "BAL-3")], key=key),
                 409, "idempotency_conflict")
    assert public_remaining(client, eid)[tt["id"]] == 1


def test_ticket_seat_field(client):
    owner, oid, eid, tt = venue(client)
    ga = create_ticket_type(client, owner, oid, eid, quantity=2)
    _, buyer = register_user(client)
    friend, friend_token = register_user(client)
    body = paid_order(client, buyer, eid, [seat_line(tt, "bal-3", "A1"), *lines((ga, 1))])
    seated = [t for t in body["tickets"] if t["ticket_type_id"] == tt["id"]]
    assert {t["seat"] for t in seated} == {"A1", "BAL-3"}
    assert [t["seat"] for t in body["tickets"] if t["ticket_type_id"] == ga["id"]] == [None]
    assert next(i for i in body["order"]["items"] if i["ticket_type_id"] == ga["id"])["seats"] is None
    t = seated[0]
    moved = post_transfer(client, buyer, t["id"], friend["email"])
    assert moved.status_code == 200, moved.text
    assert moved.json()["ticket"]["seat"] == t["seat"]
    assert "code" not in moved.json()["ticket"]  # the previous holder never sees the new code
    held = list_me_tickets(client, friend_token)[0]
    assert held["seat"] == t["seat"]
    checked = check_in(client, owner, oid, eid, held["code"])
    assert checked.status_code == 200 and checked.json()["ticket"]["seat"] == t["seat"], checked.text
    assert {s["label"] for s in seat_map(client, eid, tt["id"]) if s["status"] == "sold"} == {"A1", "BAL-3"}
    assert reconcile_rows() == []


@pytest.mark.parametrize("release", ["cancel", "expiry", "refund"])
@pytest.mark.parametrize("waitlisted", [False, True])
def test_seat_release_waitlist(client, release, waitlisted):
    owner, oid, eid, tt = venue(client, ["First", "Second"])
    (_, buyer), (_, first_waiter), (_, next_waiter) = register_many(3)
    original = create_order(client, buyer, eid, [seat_line(tt, "SECOND", "FIRST")])
    if release == "refund":
        r = pay_order(client, buyer, original["order"]["id"])
        assert r.status_code == 200, r.text
        original = r.json()
    if waitlisted:
        assert join(client, first_waiter, eid, tt["id"]) == 1
        assert join(client, next_waiter, eid, tt["id"]) == 2
    if release == "cancel":
        assert cancel_order(client, buyer, original["order"]["id"]).status_code == 200
    elif release == "expiry":
        backdate_order(original["order"]["id"])
        poll_until(lambda: (lambda r: (r.json()["order"]["status"] == "expired", r))(
            get_order(client, buyer, original["order"]["id"])), timeout=15)
    else:
        # Free the second-created seat first; the first waiter must get that actual seat.
        tickets = sorted(original["tickets"], key=lambda t: t["seat"] == "First")
        refund_tickets(client, owner, oid, original["order"]["id"], [tickets[0]])
        if waitlisted:
            assert list_me_orders(client, first_waiter)[0]["items"][0]["seats"] == ["Second"]
        refund_tickets(client, owner, oid, original["order"]["id"], [tickets[1]])
    if waitlisted:
        orders = [list_me_orders(client, tok) for tok in (first_waiter, next_waiter)]
        assert all(len(os) == 1 and os[0]["status"] == "pending" for os in orders), orders
        expected = ["Second", "First"] if release == "refund" else ["First", "Second"]
        assert [os[0]["items"][0]["seats"][0] for os in orders] == expected
        for tok, os, label in zip((first_waiter, next_waiter), orders, expected):
            r = pay_order(client, tok, os[0]["id"])
            assert r.status_code == 200 and r.json()["tickets"][0]["seat"] == label, r.text
        assert all(s["status"] == "sold" for s in seat_map(client, eid, tt["id"]))
    else:
        assert all(s["status"] == "available" for s in seat_map(client, eid, tt["id"]))
        assert public_remaining(client, eid)[tt["id"]] == 2
    assert reconcile_rows() == []


def test_seat_free_promotion_and_event_cancel(client):
    owner, oid, eid, tt = venue(client, ["Free"], price_cents=0)
    (_, buyer), (_, waiter) = register_many(2)
    original = create_order(client, buyer, eid, [seat_line(tt, "free")])
    assert original["order"]["status"] == "paid" and original["tickets"][0]["seat"] == "Free"
    join(client, waiter, eid, tt["id"])
    refund_tickets(client, owner, oid, original["order"]["id"], original["tickets"])
    promoted = list_me_orders(client, waiter)[0]
    assert promoted["status"] == "paid" and promoted["items"][0]["seats"] == ["Free"]
    assert list_me_tickets(client, waiter)[0]["seat"] == "Free"
    # Event cancellation clears both held and sold seats, and does not promote.
    paid_tt = seated_type(client, owner, oid, eid, ["Held", "Sold"])
    held = create_order(client, buyer, eid, [seat_line(paid_tt, "Held")])
    sold = paid_order(client, buyer, eid, [seat_line(paid_tt, "Sold")])
    join(client, waiter, eid, paid_tt["id"])
    assert cancel_event(client, owner, oid, eid).status_code == 200
    assert get_order(client, buyer, held["order"]["id"]).json()["order"]["status"] == "cancelled"
    assert get_order(client, buyer, sold["order"]["id"]).json()["tickets"][0]["status"] == "void"
    assert len(list_me_orders(client, waiter)) == 1
    assert reconcile_rows() == []


def test_seated_order_promo_pricing(client):
    owner, oid, eid, tt = venue(client, ["A1", "A2"], fee_cents=100)
    ga = create_ticket_type(client, owner, oid, eid, quantity=1, price_cents=500, fee_cents=50)
    r = client.patch(f"/api/orgs/{oid}/events/{eid}", headers=auth(owner),
                     json={"tax_rate_bps": 1000})
    assert r.status_code == 200, r.text
    promo = create_promo(client, owner, oid, eid, discount_type="percent", discount_value=25,
                         ticket_type_ids=[tt["id"]])
    _, buyer = register_user(client)
    key = idem_key()
    r = post_promo_order(client, buyer, eid, [seat_line(tt, "a2", "a1"), *lines((ga, 1))],
                         code=promo["code"], key=key)
    assert r.status_code == 201, r.text
    body = r.json()
    order = body["order"]
    assert [order[k] for k in ("subtotal_cents", "discount_cents", "fees_cents", "tax_cents", "total_cents")] == [2500, 500, 250, 225, 2475]
    items = {i["ticket_type_id"]: i for i in order["items"]}
    assert items[tt["id"]]["seats"] == ["A1", "A2"]
    assert items[ga["id"]]["seats"] is None
    assert items[tt["id"]]["unit_discount_cents"] == 250
    assert items[ga["id"]]["unit_discount_cents"] == 0
    replay = post_promo_order(client, buyer, eid,
                              [*lines((ga, 1)), seat_line(tt, "A1"), seat_line(tt, "A2")],
                              code=promo["code"].lower(), key=key)
    assert replay.status_code == 201 and replay.json() == body, replay.text
    paid = pay_order(client, buyer, order["id"])
    assert paid.status_code == 200, paid.text
    seated = [t for t in paid.json()["tickets"] if t["seat"] is not None]
    assert {t["seat"] for t in seated} == {"A1", "A2"}
    assert all((t["price_paid_cents"], t["fee_cents"], t["tax_cents"]) == (750, 100, 85)
               for t in seated)
    refund_tickets(client, owner, oid, order["id"], seated)
    assert all(s["status"] == "available" for s in seat_map(client, eid, tt["id"]))
    assert reconcile_rows() == []
