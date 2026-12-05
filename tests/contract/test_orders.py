"""Orders and payments contract: D1-D11, D14-D17 (sequential part), D19-D25.

Shapes follow DECISIONS 38-49. D12, D13 and the concurrent part of D17 live in
tests/concurrency/. D18 (card never stored) is P5.

Note (D2): the cancelled-event case is P3 (no cancel route yet), so only draft,
unknown and malformed event ids are tested here.
Note (D8): header values that are not legal HTTP field characters (DEL, C0
controls) may be refused by the HTTP layer before the app sees them; for those
only the 400 status is asserted. Tab and non-ASCII bytes are legal on the wire
and must get the full 400 validation_error envelope.
Note (D16): per DECISIONS 44 (revised), any card_number value other than the
two test strings (another string, a number, null, a list) is 400 invalid_card;
only a missing field, an extra field or a non-object body is validation_error.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone

from conftest import (
    CODE_RE,
    DECLINED_CARD,
    GOOD_CARD,
    ORDER_HOLD_SECONDS,
    assert_error,
    assert_json,
    assert_order_shape,
    assert_page,
    assert_ticket_shape,
    assert_ts,
    auth,
    backdate_order,
    cancel_order,
    create_event,
    create_order,
    create_ticket_type,
    db_ticket_count,
    get_order,
    idem_key,
    ledger_rows,
    lines,
    member_remaining,
    new_member,
    owner_with_org,
    paid_order,
    pay_order,
    post_order,
    public_remaining,
    random_id,
    register_user,
    sale_event,
)


def _me_orders(client, tok):
    return assert_page(client.get("/api/me/orders", params={"limit": 100}, headers=auth(tok)))["items"]


def _me_tickets(client, tok):
    return assert_page(client.get("/api/me/tickets", params={"limit": 100}, headers=auth(tok)))["items"]


def _org_orders(client, tok, org_id):
    return assert_page(client.get(f"/api/orgs/{org_id}/orders", params={"limit": 100},
                                  headers=auth(tok)))["items"]


def _now():
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------
# D1
# --------------------------------------------------------------------------

def test_order_create(client):
    _, tok, org = owner_with_org(client)
    ev, (a, b) = sale_event(client, tok, org["id"], [
        {"name": "A", "price_cents": 2500, "quantity": 10},
        {"name": "B", "price_cents": 1000, "quantity": 5},
    ])
    buyer, b_tok = register_user(client)

    before = _now()
    # Lines sent in reverse creation order; items come back in creation order.
    r = post_order(client, b_tok, ev["id"], lines((b, 1), (a, 2)))
    assert r.status_code == 201, f"{r.status_code} {r.text}"
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == {"order", "tickets"}, body
    order = body["order"]
    assert_order_shape(order, status="pending", event_id=ev["id"], user_id=buyer["id"])
    assert body["tickets"] == []
    assert order["items"] == [
        {"ticket_type_id": a["id"], "quantity": 2, "unit_price_cents": 2500},
        {"ticket_type_id": b["id"], "quantity": 1, "unit_price_cents": 1000},
    ]
    assert order["total_cents"] == 6000 and type(order["total_cents"]) is int
    assert order["paid_at"] is None and order["card_last4"] is None

    # expires_at is about now + ORDER_HOLD_SECONDS.
    exp = assert_ts(order["expires_at"])
    created = assert_ts(order["created_at"])
    assert abs((exp - created).total_seconds() - ORDER_HOLD_SECONDS) <= 5, order
    expected = before + timedelta(seconds=ORDER_HOLD_SECONDS)
    assert abs((exp - expected).total_seconds()) <= 60, (order, before)

    # Inventory is held: public and member detail both show it.
    assert public_remaining(client, ev["id"]) == {a["id"]: 8, b["id"]: 4}
    assert member_remaining(client, tok, org["id"], ev["id"]) == {a["id"]: 8, b["id"]: 4}

    # GET returns the same order.
    g = get_order(client, b_tok, order["id"])
    assert g.status_code == 200, g.text
    assert g.json() == body

    # A pending order writes no ledger entry and issues no ticket.
    assert ledger_rows(order["id"]) == []
    assert db_ticket_count(order["id"]) == 0

    # No auth: 401, nothing held.
    assert_error(post_order(client, None, ev["id"], lines((a, 1))), 401, "unauthenticated")
    assert public_remaining(client, ev["id"]) == {a["id"]: 8, b["id"]: 4}


# --------------------------------------------------------------------------
# D2
# --------------------------------------------------------------------------

def test_order_event_404(client):
    _, tok, org = owner_with_org(client)
    draft = create_event(client, tok, org["id"], starts_at_local="2030-06-01T19:00",
                         ends_at_local="2030-06-01T22:00")
    d_tt = create_ticket_type(client, tok, org["id"], draft["id"], quantity=5)
    _, b_tok = register_user(client)

    key = idem_key()
    assert_error(post_order(client, b_tok, draft["id"], lines((d_tt, 1)), key=key), 404, "not_found")
    for eid in (random_id(), "not-an-id", "123", "00000000-0000-0000-0000-000000000000"):
        assert_error(post_order(client, b_tok, eid, lines((d_tt, 1))), 404, "not_found")
    # The draft owner gets 404 too: orders need a published event.
    assert_error(post_order(client, tok, draft["id"], lines((d_tt, 1))), 404, "not_found")
    assert member_remaining(client, tok, org["id"], draft["id"]) == {d_tt["id"]: 5}
    assert _me_orders(client, b_tok) == []

    # The 404 did not use up the key.
    ev, (tt,) = sale_event(client, tok, org["id"], [{"quantity": 5}])
    r = post_order(client, b_tok, ev["id"], lines((tt, 1)), key=key)
    assert r.status_code == 201, r.text


# --------------------------------------------------------------------------
# D3
# --------------------------------------------------------------------------

def test_order_all_or_nothing(client):
    _, tok, org = owner_with_org(client)
    ev, (a, b) = sale_event(client, tok, org["id"], [
        {"name": "A", "price_cents": 500, "quantity": 10},
        {"name": "B", "price_cents": 700, "quantity": 2},
    ])
    _, b_tok = register_user(client)

    # Second line can't be filled: nothing held on the first.
    assert_error(post_order(client, b_tok, ev["id"], lines((a, 3), (b, 3))), 409, "sold_out")
    assert public_remaining(client, ev["id"]) == {a["id"]: 10, b["id"]: 2}
    assert _me_orders(client, b_tok) == []

    o = create_order(client, b_tok, ev["id"], lines((a, 3), (b, 2)))
    assert o["order"]["total_cents"] == 3 * 500 + 2 * 700
    assert public_remaining(client, ev["id"]) == {a["id"]: 7, b["id"]: 0}

    assert_error(post_order(client, b_tok, ev["id"], lines((a, 1), (b, 1))), 409, "sold_out")
    assert_error(post_order(client, b_tok, ev["id"], lines((b, 1), (a, 1))), 409, "sold_out")
    assert_error(post_order(client, b_tok, ev["id"], lines((a, 8))), 409, "sold_out")
    assert public_remaining(client, ev["id"]) == {a["id"]: 7, b["id"]: 0}
    assert [x["id"] for x in _me_orders(client, b_tok)] == [o["order"]["id"]]

    # Exactly the remaining amount still works.
    create_order(client, b_tok, ev["id"], lines((a, 7)))
    assert public_remaining(client, ev["id"]) == {a["id"]: 0, b["id"]: 0}


# --------------------------------------------------------------------------
# D4
# --------------------------------------------------------------------------

def test_order_foreign_tt(client):
    _, tok, org = owner_with_org(client)
    ev1, (a,) = sale_event(client, tok, org["id"], [{"quantity": 5}])
    ev2, (b,) = sale_event(client, tok, org["id"], [{"quantity": 5}])
    draft = create_event(client, tok, org["id"])
    d_tt = create_ticket_type(client, tok, org["id"], draft["id"], quantity=5)
    _, x_tok, org_x = owner_with_org(client)
    ev3, (c,) = sale_event(client, x_tok, org_x["id"], [{"quantity": 5}])
    _, b_tok = register_user(client)

    bad_lines = [
        lines((b, 1)),                     # sibling event, same org
        lines((a, 1), (b, 1)),             # one good line, one foreign
        lines((c, 1)),                     # another org's event
        lines((d_tt, 1)),                  # a draft event's ticket type
        lines((random_id(), 1)),           # unknown id
        lines(("not-a-uuid", 1)),          # malformed id
        lines((a, 1), ("", 1)),
    ]
    for items in bad_lines:
        assert_error(post_order(client, b_tok, ev1["id"], items), 400, "validation_error")

    assert public_remaining(client, ev1["id"]) == {a["id"]: 5}
    assert public_remaining(client, ev2["id"]) == {b["id"]: 5}
    assert public_remaining(client, ev3["id"]) == {c["id"]: 5}
    assert _me_orders(client, b_tok) == []


# --------------------------------------------------------------------------
# D5
# --------------------------------------------------------------------------

def test_max_per_order_merged(client):
    _, tok, org = owner_with_org(client)
    ev, (a, d, c) = sale_event(client, tok, org["id"], [
        {"name": "A", "price_cents": 300, "quantity": 100, "max_per_order": 4},
        {"name": "Default", "price_cents": 100, "quantity": 100},
        {"name": "Scarce", "price_cents": 100, "quantity": 2, "max_per_order": 5},
    ])
    assert d["max_per_order"] == 10
    _, b_tok = register_user(client)
    eid = ev["id"]

    for items in (lines((a, 2), (a, 3)), lines((a, 5)), lines((a, 1), (a, 1), (a, 1), (a, 1), (a, 1)),
                  lines((d, 11)), lines((d, 6), (d, 5)), lines((a, 1), (d, 11)),
                  lines((c, 6))):  # over max beats sold_out (400 before 409)
        assert_error(post_order(client, b_tok, eid, items), 400, "max_per_order_exceeded")

    # Shape errors are validation_error.
    tid = a["id"]
    bad_bodies = [
        {"items": []},
        {"items": [{"ticket_type_id": tid, "quantity": 0}]},
        {"items": [{"ticket_type_id": tid, "quantity": -1}]},
        {"items": [{"ticket_type_id": tid, "quantity": "1"}]},
        {"items": [{"ticket_type_id": tid, "quantity": 1.0}]},
        {"items": [{"ticket_type_id": tid, "quantity": 1.5}]},
        {"items": [{"ticket_type_id": tid, "quantity": True}]},
        {"items": [{"ticket_type_id": tid, "quantity": None}]},
        {"items": [{"ticket_type_id": tid}]},
        {"items": [{"quantity": 1}]},
        {"items": [{"ticket_type_id": 123, "quantity": 1}]},
        {"items": [{"ticket_type_id": None, "quantity": 1}]},
        {"items": [{"ticket_type_id": tid, "quantity": 1, "extra": 1}]},
        {"items": [{"ticket_type_id": tid, "quantity": 1}], "extra": True},
        {"items": [[tid, 1]]},
        {"items": ["x"]},
        {"items": {"ticket_type_id": tid, "quantity": 1}},
        {"items": None},
        {},
    ]
    for body in bad_bodies:
        r = post_order(client, b_tok, eid, None, body=body)
        assert_error(r, 400, "validation_error")
    for raw in (b'{"items": [', b"[]", b'"items"', b"null", b""):
        r = client.post(f"/api/events/{eid}/orders", content=raw,
                        headers={**auth(b_tok), "Idempotency-Key": idem_key(),
                                 "Content-Type": "application/json"})
        assert_error(r, 400, "validation_error")

    assert public_remaining(client, eid) == {a["id"]: 100, d["id"]: 100, c["id"]: 2}
    assert _me_orders(client, b_tok) == []

    # Split lines within the limit are merged into one item.
    o = create_order(client, b_tok, eid, lines((a, 2), (d, 4), (a, 2), (d, 6)))["order"]
    assert o["items"] == [
        {"ticket_type_id": a["id"], "quantity": 4, "unit_price_cents": 300},
        {"ticket_type_id": d["id"], "quantity": 10, "unit_price_cents": 100},
    ]
    assert o["total_cents"] == 4 * 300 + 10 * 100
    assert public_remaining(client, eid) == {a["id"]: 96, d["id"]: 90, c["id"]: 2}
    # Within max but over remaining: sold_out, not max_per_order_exceeded.
    assert_error(post_order(client, b_tok, eid, lines((c, 3))), 409, "sold_out")


# --------------------------------------------------------------------------
# D6
# --------------------------------------------------------------------------

def test_sales_closed(client):
    """Ordering after the event has started is sales_closed, whatever the window says."""
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    future = _iso(_now() + timedelta(days=30))
    past = _iso(_now() - timedelta(days=30))
    # Event over and done.
    done, (t1, t2) = sale_event(client, tok, oid, [
        {"name": "No window", "quantity": 5},
        {"name": "Open window", "quantity": 5, "sales_start": past, "sales_end": future},
    ], **{"timezone": "UTC", "starts_at_local": "2020-01-01T10:00", "ends_at_local": "2020-01-01T12:00"})
    # Event started yesterday and still running.
    start = _now() - timedelta(days=1)
    running, (t3,) = sale_event(client, tok, oid, [{"quantity": 5, "sales_end": future}], **{
        "timezone": "UTC",
        "starts_at_local": start.strftime("%Y-%m-%dT%H:%M"),
        "ends_at_local": (start + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M"),
    })
    _, b_tok = register_user(client)

    for eid, items in ((done["id"], lines((t1, 1))), (done["id"], lines((t2, 1))),
                       (done["id"], lines((t1, 1), (t2, 1))), (running["id"], lines((t3, 1))),
                       (done["id"], lines((t1, 5), (t2, 5))),
                       (running["id"], lines((t3, 6)))):  # sales_closed beats sold_out
        assert_error(post_order(client, b_tok, eid, items), 409, "sales_closed")
    # Bad input on a started event is still 400 first.
    assert_error(post_order(client, b_tok, done["id"], lines((t1, 0))), 400, "validation_error")
    assert_error(post_order(client, b_tok, done["id"], lines((t1, 11))), 400, "max_per_order_exceeded")
    assert_error(post_order(client, b_tok, done["id"], lines((t1, 1)), key=None), 400, "validation_error")

    # idempotency_conflict comes before sales_closed.
    open_ev, (ot,) = sale_event(client, tok, oid, [{"quantity": 5}])
    key = idem_key()
    assert post_order(client, b_tok, open_ev["id"], lines((ot, 1)), key=key).status_code == 201
    assert_error(post_order(client, b_tok, done["id"], lines((t1, 1)), key=key), 409, "idempotency_conflict")

    assert public_remaining(client, done["id"]) == {t1["id"]: 5, t2["id"]: 5}
    assert public_remaining(client, running["id"]) == {t3["id"]: 5}


# --------------------------------------------------------------------------
# D7
# --------------------------------------------------------------------------

def test_free_order(client):
    _, tok, org = owner_with_org(client)
    ev, (free, paid) = sale_event(client, tok, org["id"], [
        {"name": "Free", "price_cents": 0, "quantity": 5},
        {"name": "Paid", "price_cents": 1200, "quantity": 5},
    ])
    buyer, b_tok = register_user(client)

    r = post_order(client, b_tok, ev["id"], lines((free, 2), (free, 1)))
    assert r.status_code == 201, r.text
    body = r.json()
    order, tickets = body["order"], body["tickets"]
    assert_order_shape(order, status="paid", event_id=ev["id"], user_id=buyer["id"])
    assert order["total_cents"] == 0
    assert order["expires_at"] is None
    assert_ts(order["paid_at"])
    assert order["card_last4"] is None
    assert order["items"] == [{"ticket_type_id": free["id"], "quantity": 3, "unit_price_cents": 0}]
    assert len(tickets) == 3
    for t in tickets:
        assert_ticket_shape(t, order_id=order["id"], holder=buyer)
        assert t["event_id"] == ev["id"] and t["ticket_type_id"] == free["id"]
        assert t["price_cents"] == 0 and t["status"] == "valid" and t["checked_in_at"] is None
    assert len({t["code"] for t in tickets}) == 3
    assert len({t["id"] for t in tickets}) == 3

    # Sold, no ledger entry, tickets persisted once.
    assert public_remaining(client, ev["id"]) == {free["id"]: 2, paid["id"]: 5}
    assert ledger_rows(order["id"]) == []
    assert db_ticket_count(order["id"]) == 3
    g = get_order(client, b_tok, order["id"])
    assert g.status_code == 200 and g.json() == body, g.text
    mine = _me_tickets(client, b_tok)
    assert [t["id"] for t in mine] == [t["id"] for t in tickets]

    # Already paid: pay and cancel are invalid_order_state.
    assert_error(pay_order(client, b_tok, order["id"]), 409, "invalid_order_state")
    assert_error(cancel_order(client, b_tok, order["id"]), 409, "invalid_order_state")
    assert ledger_rows(order["id"]) == []

    # Mixed free and paid lines: total above 0, so it is a normal pending order.
    mixed = create_order(client, b_tok, ev["id"], lines((free, 1), (paid, 1)))
    assert_order_shape(mixed["order"], status="pending")
    assert mixed["order"]["total_cents"] == 1200
    assert mixed["tickets"] == []
    assert_ts(mixed["order"]["expires_at"])
    assert public_remaining(client, ev["id"]) == {free["id"]: 1, paid["id"]: 4}


# --------------------------------------------------------------------------
# D8
# --------------------------------------------------------------------------

def _printable_key(n: int) -> str:
    chars = "".join(chr(c) for c in range(0x21, 0x7F))
    body = (chars + " ") * (n // len(chars) + 2)
    key = body[:n]
    # Leading/trailing whitespace is stripped by HTTP parsers; keep the ends visible.
    return "A" + key[1:-1] + "Z" if n >= 2 else "A"


def test_idem_key_format(client):
    _, tok, org = owner_with_org(client)
    ev, (tt,) = sale_event(client, tok, org["id"], [{"quantity": 50}])
    _, b_tok = register_user(client)
    eid, items = ev["id"], lines((tt, 1))

    # Missing, empty, too long, or illegal characters: 400 validation_error.
    assert_error(post_order(client, b_tok, eid, items, key=None), 400, "validation_error")
    for bad in ("", "a" * 256, _printable_key(256), "a" * 1000, b"caf\xc3\xa9", b"key\x80\xff",
                b"tab\there"):
        assert_error(post_order(client, b_tok, eid, items, key=bad), 400, "validation_error")
    # Illegal HTTP field bytes: the app or the HTTP layer must refuse with 400.
    for bad in (b"del\x7fkey", b"ctl\x01key", b"esc\x1bkey"):
        r = post_order(client, b_tok, eid, items, key=bad)
        assert r.status_code == 400, f"{bad!r}: {r.status_code} {r.text[:200]}"
        if r.headers.get("content-type", "").startswith("application/json"):
            assert_error(r, 400, "validation_error")

    assert public_remaining(client, eid) == {tt["id"]: 50}
    assert _me_orders(client, b_tok) == []

    # 1 and 255 printable characters (including inner spaces and symbols) are fine.
    ok_keys = ["x", _printable_key(255), "a b~!@#$%^&*()_+{}|:\"<>?`-=[]\\;',./", "Z" * 255]
    for k in ok_keys:
        assert len(k) <= 255
        r = post_order(client, b_tok, eid, items, key=k)
        assert r.status_code == 201, f"key len {len(k)}: {r.status_code} {r.text}"
    assert len(_me_orders(client, b_tok)) == len(ok_keys)
    assert public_remaining(client, eid) == {tt["id"]: 50 - len(ok_keys)}


# --------------------------------------------------------------------------
# D9
# --------------------------------------------------------------------------

def test_idem_replay(client):
    _, tok, org = owner_with_org(client)
    ev, (a, b) = sale_event(client, tok, org["id"], [
        {"name": "A", "price_cents": 1000, "quantity": 20},
        {"name": "B", "price_cents": 400, "quantity": 20},
    ])
    buyer, b_tok = register_user(client)
    eid = ev["id"]
    key = idem_key()

    r1 = post_order(client, b_tok, eid, lines((a, 1), (a, 1), (b, 1)), key=key)
    assert r1.status_code == 201, r1.text
    first = r1.json()
    for variant in (lines((a, 1), (a, 1), (b, 1)), lines((b, 1), (a, 2)), lines((a, 2), (b, 1)),
                    lines((b, 1), (a, 1), (a, 1))):
        r = post_order(client, b_tok, eid, variant, key=key)
        assert r.status_code == 201, f"{variant}: {r.status_code} {r.text}"
        assert r.json() == first
    assert public_remaining(client, eid) == {a["id"]: 18, b["id"]: 19}
    assert [o["id"] for o in _me_orders(client, b_tok)] == [first["order"]["id"]]

    # The replay is the original response even after the order changed.
    assert pay_order(client, b_tok, first["order"]["id"]).status_code == 200
    r = post_order(client, b_tok, eid, lines((b, 1), (a, 2)), key=key)
    assert r.status_code == 201 and r.json() == first, r.text
    assert ledger_rows(first["order"]["id"]) == [("payment", 2400)]
    assert db_ticket_count(first["order"]["id"]) == 3

    # Free order replay: same tickets, nothing new issued.
    free_ev, (f,) = sale_event(client, tok, org["id"], [{"price_cents": 0, "quantity": 10}])
    fkey = idem_key()
    f1 = post_order(client, b_tok, free_ev["id"], lines((f, 2)), key=fkey)
    assert f1.status_code == 201, f1.text
    f2 = post_order(client, b_tok, free_ev["id"], lines((f, 1), (f, 1)), key=fkey)
    assert f2.status_code == 201 and f2.json() == f1.json(), f2.text
    assert db_ticket_count(f1.json()["order"]["id"]) == 2
    assert public_remaining(client, free_ev["id"]) == {f["id"]: 8}

    # Keys are per user: another user with the same key gets their own order.
    other, o_tok = register_user(client)
    r = post_order(client, o_tok, eid, lines((a, 1), (a, 1), (b, 1)), key=key)
    assert r.status_code == 201, r.text
    assert r.json()["order"]["id"] != first["order"]["id"]
    assert r.json()["order"]["user_id"] == other["id"]
    assert public_remaining(client, eid) == {a["id"]: 16, b["id"]: 18}
    assert len(_me_orders(client, b_tok)) == 2  # paid order + free order


# --------------------------------------------------------------------------
# D10
# --------------------------------------------------------------------------

def test_idem_conflict(client):
    _, tok, org = owner_with_org(client)
    ev, (a, b) = sale_event(client, tok, org["id"], [
        {"name": "A", "quantity": 3}, {"name": "B", "quantity": 3},
    ])
    ev2, (c,) = sale_event(client, tok, org["id"], [{"quantity": 3}])
    _, b_tok = register_user(client)
    key = idem_key()

    first = create_order(client, b_tok, ev["id"], lines((a, 1)), key=key)
    for items in (lines((a, 2)), lines((b, 1)), lines((a, 1), (b, 1)),
                  lines((a, 5))):  # would also be sold_out: conflict comes first
        assert_error(post_order(client, b_tok, ev["id"], items, key=key), 409, "idempotency_conflict")
    # Same lines, different event: different body.
    assert_error(post_order(client, b_tok, ev2["id"], lines((c, 1)), key=key), 409, "idempotency_conflict")
    # 400s come before the conflict.
    assert_error(post_order(client, b_tok, ev["id"], lines((a, 0)), key=key), 400, "validation_error")
    assert_error(post_order(client, b_tok, ev["id"], lines((a, 11)), key=key), 400, "max_per_order_exceeded")
    assert_error(post_order(client, b_tok, ev["id"], lines((c, 1)), key=key), 400, "validation_error")

    assert public_remaining(client, ev["id"]) == {a["id"]: 2, b["id"]: 3}
    assert public_remaining(client, ev2["id"]) == {c["id"]: 3}
    assert [o["id"] for o in _me_orders(client, b_tok)] == [first["order"]["id"]]
    # The original body still replays.
    r = post_order(client, b_tok, ev["id"], lines((a, 1)), key=key)
    assert r.status_code == 201 and r.json() == first


# --------------------------------------------------------------------------
# D11
# --------------------------------------------------------------------------

def test_idem_failure_reusable(client):
    _, tok, org = owner_with_org(client)
    future = _iso(_now() + timedelta(days=60))
    ev, (a, closed) = sale_event(client, tok, org["id"], [
        {"name": "A", "quantity": 5},
        {"name": "Not yet", "quantity": 5, "sales_start": future},
    ])
    ev2, (other_tt,) = sale_event(client, tok, org["id"], [{"quantity": 5}])
    draft = create_event(client, tok, org["id"])
    create_ticket_type(client, tok, org["id"], draft["id"])
    _, b_tok = register_user(client)
    eid = ev["id"]

    failures = [
        (eid, lines((a, 6)), 409, "sold_out"),
        (eid, lines((closed, 1)), 409, "sales_closed"),
        (eid, lines((a, 11)), 400, "max_per_order_exceeded"),
        (eid, lines((other_tt, 1)), 400, "validation_error"),
        (draft["id"], lines((a, 1)), 404, "not_found"),
    ]
    for i, (fail_eid, items, status, code) in enumerate(failures):
        key = idem_key(f"reuse{i}")
        assert_error(post_order(client, b_tok, fail_eid, items, key=key), status, code)
        r = post_order(client, b_tok, eid, lines((a, 1)), key=key)
        assert r.status_code == 201, f"key after {code}: {r.status_code} {r.text}"
    assert public_remaining(client, eid) == {a["id"]: 0, closed["id"]: 5}

    # Sold out with this exact body, then inventory comes back: the same key and body succeed.
    key = idem_key("retry")
    assert_error(post_order(client, b_tok, eid, lines((a, 1)), key=key), 409, "sold_out")
    victim = _me_orders(client, b_tok)[0]["id"]
    assert cancel_order(client, b_tok, victim).status_code == 200
    r = post_order(client, b_tok, eid, lines((a, 1)), key=key)
    assert r.status_code == 201, r.text
    assert public_remaining(client, eid) == {a["id"]: 0, closed["id"]: 5}
    assert len(_me_orders(client, b_tok)) == 6


# --------------------------------------------------------------------------
# D14
# --------------------------------------------------------------------------

def test_pay_success(client):
    owner, tok, org = owner_with_org(client)
    ev, (a, b) = sale_event(client, tok, org["id"], [
        {"name": "A", "price_cents": 2500, "quantity": 10},
        {"name": "B", "price_cents": 1000, "quantity": 5},
    ])
    buyer, b_tok = register_user(client)
    created = create_order(client, b_tok, ev["id"], lines((a, 2), (b, 1)))["order"]

    r = pay_order(client, b_tok, created["id"])
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == {"order", "tickets"}, body
    order, tickets = body["order"], body["tickets"]
    assert_order_shape(order, status="paid", event_id=ev["id"], user_id=buyer["id"])
    assert order["id"] == created["id"]
    assert order["total_cents"] == 6000
    assert order["items"] == created["items"]
    assert order["expires_at"] == created["expires_at"]
    assert order["created_at"] == created["created_at"]
    assert order["card_last4"] == "4242"
    assert assert_ts(order["paid_at"]) >= assert_ts(order["created_at"])

    assert len(tickets) == 3
    for t in tickets:
        assert_ticket_shape(t, order_id=order["id"], holder=buyer)
        assert t["event_id"] == ev["id"] and t["status"] == "valid" and t["checked_in_at"] is None
    by_tt = sorted((t["ticket_type_id"], t["price_cents"]) for t in tickets)
    assert by_tt == sorted([(a["id"], 2500), (a["id"], 2500), (b["id"], 1000)])
    assert len({t["code"] for t in tickets}) == 3

    # One payment ledger entry for the total; tickets persisted once; held became sold.
    assert ledger_rows(order["id"]) == [("payment", 6000)]
    assert db_ticket_count(order["id"]) == 3
    assert public_remaining(client, ev["id"]) == {a["id"]: 8, b["id"]: 4}

    g = get_order(client, b_tok, order["id"])
    assert g.status_code == 200 and g.json() == body, g.text
    assert {t["id"] for t in _me_tickets(client, b_tok)} == {t["id"] for t in tickets}

    # Paying again: 409, nothing charged or issued twice.
    assert_error(pay_order(client, b_tok, order["id"]), 409, "invalid_order_state")
    assert ledger_rows(order["id"]) == [("payment", 6000)]
    assert db_ticket_count(order["id"]) == 3

    # A later price change does not touch issued tickets or the order.
    p = client.patch(f"/api/orgs/{org['id']}/events/{ev['id']}/ticket-types/{a['id']}",
                     json={"price_cents": 9999}, headers=auth(tok))
    assert p.status_code == 200, p.text
    g2 = get_order(client, b_tok, order["id"]).json()
    assert g2 == body


# --------------------------------------------------------------------------
# D15
# --------------------------------------------------------------------------

def test_pay_declined(client):
    _, tok, org = owner_with_org(client)
    ev, (tt,) = sale_event(client, tok, org["id"], [{"price_cents": 1500, "quantity": 4}])
    _, b_tok = register_user(client)
    created = create_order(client, b_tok, ev["id"], lines((tt, 2)))
    oid = created["order"]["id"]

    for _ in range(2):
        r = pay_order(client, b_tok, oid, DECLINED_CARD)
        assert_error(r, 402, "payment_declined")
        assert DECLINED_CARD not in r.text

    g = get_order(client, b_tok, oid)
    assert g.status_code == 200
    assert g.json() == created  # still pending, no card_last4, no tickets
    assert ledger_rows(oid) == []
    assert db_ticket_count(oid) == 0
    assert public_remaining(client, ev["id"]) == {tt["id"]: 2}

    # The order can still be paid with a good card.
    r = pay_order(client, b_tok, oid)
    assert r.status_code == 200, r.text
    assert r.json()["order"]["card_last4"] == "4242"
    assert ledger_rows(oid) == [("payment", 3000)]


# --------------------------------------------------------------------------
# D16
# --------------------------------------------------------------------------

def test_pay_invalid_card(client):
    _, tok, org = owner_with_org(client)
    ev, (tt,) = sale_event(client, tok, org["id"], [{"price_cents": 800, "quantity": 4}])
    _, b_tok = register_user(client)
    created = create_order(client, b_tok, ev["id"], lines((tt, 1)))
    oid = created["order"]["id"]
    path = f"/api/orders/{oid}/pay"

    invalid_values = [
        "4242 4242 4242 4242", "", "4242424242424241", "4000000000000001", "4242-4242-4242-4242",
        " 4242424242424242", "4242424242424242 ", "42424242424242424", "424242424242424", "abc",
        "4000 0000 0000 0002", "٤٢٤٢424242424242",
        4242424242424242, 4000000000000002, 0, 4242424242424242.0, None, True,
        [GOOD_CARD], {"number": GOOD_CARD},
    ]
    for value in invalid_values:
        r = client.post(path, json={"card_number": value}, headers=auth(b_tok))
        assert_error(r, 400, "invalid_card")
        if isinstance(value, str) and len(value) > 8:
            assert value not in r.text, "error echoes the card value"

    # Missing field, extra fields, or a non-object body: validation_error.
    for body in ({}, {"card_number": GOOD_CARD, "cvv": "123"}, {"card": GOOD_CARD}, [GOOD_CARD],
                 GOOD_CARD, 4242424242424242):
        r = client.post(path, json=body, headers=auth(b_tok))
        assert_error(r, 400, "validation_error")
        assert GOOD_CARD not in r.text
    for raw in (b'{"card_number": ', b"", b"[]", b"null"):
        r = client.post(path, content=raw, headers={**auth(b_tok), "Content-Type": "application/json"})
        assert_error(r, 400, "validation_error")

    g = get_order(client, b_tok, oid)
    assert g.json() == created
    assert ledger_rows(oid) == []
    assert db_ticket_count(oid) == 0
    assert pay_order(client, b_tok, oid).status_code == 200


# --------------------------------------------------------------------------
# D19
# --------------------------------------------------------------------------

def _poll(fn, timeout=5.0, interval=0.2):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        ok, last = fn()
        if ok:
            return last
        time.sleep(interval)
    raise AssertionError(f"condition not reached within {timeout}s; last={last!r}")


def test_expiry_releases(client):
    _, tok, org = owner_with_org(client)
    ev, (tt,) = sale_event(client, tok, org["id"], [{"price_cents": 500, "quantity": 3}])
    buyer, b_tok = register_user(client)
    _, k_tok = register_user(client)
    created = create_order(client, b_tok, ev["id"], lines((tt, 2)))["order"]
    keeper = create_order(client, k_tok, ev["id"], lines((tt, 1)))["order"]
    assert public_remaining(client, ev["id"]) == {tt["id"]: 0}

    backdate_order(created["id"])
    _poll(lambda: (lambda rem: (rem == {tt["id"]: 2}, rem))(public_remaining(client, ev["id"])))
    order = _poll(lambda: (lambda o: (o["status"] == "expired", o))(get_order(client, b_tok, created["id"]).json()["order"]))
    assert_order_shape(order, status="expired")
    assert order["paid_at"] is None and order["card_last4"] is None
    assert assert_ts(order["expires_at"]) < assert_ts(created["expires_at"])  # the backdated value is kept
    assert get_order(client, b_tok, created["id"]).json()["tickets"] == []
    assert [o["status"] for o in _me_orders(client, b_tok)] == ["expired"]
    assert member_remaining(client, tok, org["id"], ev["id"]) == {tt["id"]: 2}

    # An order that is not due stays pending.
    assert get_order(client, k_tok, keeper["id"]).json()["order"]["status"] == "pending"

    # Expired orders can't be paid or cancelled; the released units can be bought.
    assert_error(pay_order(client, b_tok, created["id"]), 409, "invalid_order_state")
    assert_error(cancel_order(client, b_tok, created["id"]), 409, "invalid_order_state")
    create_order(client, b_tok, ev["id"], lines((tt, 2)))
    assert public_remaining(client, ev["id"]) == {tt["id"]: 0}
    assert ledger_rows(created["id"]) == []


# --------------------------------------------------------------------------
# D20
# --------------------------------------------------------------------------

def test_pay_after_expiry(client):
    _, tok, org = owner_with_org(client)
    ev, (tt,) = sale_event(client, tok, org["id"], [{"price_cents": 700, "quantity": 10}])
    _, b_tok = register_user(client)
    o_pay, o_cancel, o_decl, o_bad = (create_order(client, b_tok, ev["id"], lines((tt, 2)))["order"]
                                      for _ in range(4))
    assert public_remaining(client, ev["id"]) == {tt["id"]: 2}

    backdate_order(o_pay["id"])
    assert_error(pay_order(client, b_tok, o_pay["id"]), 409, "invalid_order_state")
    g = get_order(client, b_tok, o_pay["id"]).json()
    assert g["order"]["status"] == "expired" and g["tickets"] == []
    assert ledger_rows(o_pay["id"]) == [] and db_ticket_count(o_pay["id"]) == 0

    backdate_order(o_cancel["id"])
    assert_error(cancel_order(client, b_tok, o_cancel["id"]), 409, "invalid_order_state")
    assert get_order(client, b_tok, o_cancel["id"]).json()["order"]["status"] == "expired"

    # 409 comes before 402: a declined card on an expired order is still invalid_order_state.
    backdate_order(o_decl["id"])
    assert_error(pay_order(client, b_tok, o_decl["id"], DECLINED_CARD), 409, "invalid_order_state")
    assert get_order(client, b_tok, o_decl["id"]).json()["order"]["status"] == "expired"

    # 400 comes before 409.
    backdate_order(o_bad["id"])
    assert_error(pay_order(client, b_tok, o_bad["id"], "1234"), 400, "invalid_card")
    _poll(lambda: (lambda s: (s == "expired", s))(get_order(client, b_tok, o_bad["id"]).json()["order"]["status"]))

    _poll(lambda: (lambda rem: (rem == {tt["id"]: 10}, rem))(public_remaining(client, ev["id"])))
    assert member_remaining(client, tok, org["id"], ev["id"]) == {tt["id"]: 10}


# --------------------------------------------------------------------------
# D21
# --------------------------------------------------------------------------

def test_order_cancel(client):
    _, tok, org = owner_with_org(client)
    ev, (a, b) = sale_event(client, tok, org["id"], [
        {"name": "A", "price_cents": 900, "quantity": 6},
        {"name": "B", "price_cents": 0, "quantity": 6},
    ])
    _, b_tok = register_user(client)
    created = create_order(client, b_tok, ev["id"], lines((a, 2), (b, 1)))["order"]
    assert public_remaining(client, ev["id"]) == {a["id"]: 4, b["id"]: 5}

    r = cancel_order(client, b_tok, created["id"])
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == {"order"}, body
    order = body["order"]
    assert_order_shape(order, status="cancelled")
    assert order["id"] == created["id"] and order["expires_at"] == created["expires_at"]
    assert order["items"] == created["items"] and order["total_cents"] == created["total_cents"]
    assert order["paid_at"] is None and order["card_last4"] is None
    assert public_remaining(client, ev["id"]) == {a["id"]: 6, b["id"]: 6}
    g = get_order(client, b_tok, created["id"]).json()
    assert g == {"order": order, "tickets": []}

    assert_error(cancel_order(client, b_tok, created["id"]), 409, "invalid_order_state")
    assert_error(pay_order(client, b_tok, created["id"]), 409, "invalid_order_state")
    assert ledger_rows(created["id"]) == []
    assert public_remaining(client, ev["id"]) == {a["id"]: 6, b["id"]: 6}

    # A request body on cancel is ignored.
    o2 = create_order(client, b_tok, ev["id"], lines((a, 1)))["order"]
    r = client.post(f"/api/orders/{o2['id']}/cancel", json={"reason": "changed my mind"}, headers=auth(b_tok))
    assert r.status_code == 200 and r.json()["order"]["status"] == "cancelled", r.text

    # Paid and free orders can't be cancelled.
    paid = paid_order(client, b_tok, ev["id"], lines((a, 2)))
    assert_error(cancel_order(client, b_tok, paid["order"]["id"]), 409, "invalid_order_state")
    g = get_order(client, b_tok, paid["order"]["id"]).json()
    assert g["order"]["status"] == "paid" and len(g["tickets"]) == 2
    free = create_order(client, b_tok, ev["id"], lines((b, 2)))
    assert_error(cancel_order(client, b_tok, free["order"]["id"]), 409, "invalid_order_state")
    assert public_remaining(client, ev["id"]) == {a["id"]: 4, b["id"]: 4}
    assert [o["status"] for o in _me_orders(client, b_tok)] == ["cancelled", "cancelled", "paid", "paid"]


# --------------------------------------------------------------------------
# D22
# --------------------------------------------------------------------------

def test_order_action_perms(client):
    owner, o_tok, org = owner_with_org(client)
    staff, s_tok = new_member(client, o_tok, org["id"], "staff")
    co_owner, co_tok = new_member(client, o_tok, org["id"], "owner")
    ev, (tt,) = sale_event(client, o_tok, org["id"], [{"price_cents": 1000, "quantity": 20}])
    buyer, b_tok = register_user(client)
    _, other_buyer_tok = register_user(client)
    create_order(client, other_buyer_tok, ev["id"], lines((tt, 1)))
    _, x_tok, org_x = owner_with_org(client)
    _, xs_tok = new_member(client, x_tok, org_x["id"], "staff")
    _, plain_tok = register_user(client)

    order = create_order(client, b_tok, ev["id"], lines((tt, 2)))
    oid = order["order"]["id"]

    for tok in (o_tok, s_tok, co_tok):
        assert_error(pay_order(client, tok, oid), 403, "forbidden")
        assert_error(pay_order(client, tok, oid, DECLINED_CARD), 403, "forbidden")
        assert_error(pay_order(client, tok, oid, "bad-card"), 403, "forbidden")
        assert_error(cancel_order(client, tok, oid), 403, "forbidden")
    for tok in (x_tok, xs_tok, plain_tok, other_buyer_tok):
        assert_error(pay_order(client, tok, oid), 404, "not_found")
        assert_error(pay_order(client, tok, oid, "bad-card"), 404, "not_found")
        assert_error(cancel_order(client, tok, oid), 404, "not_found")
    for tok in (None, "not-a-token"):
        h = {} if tok is None else auth(tok)
        assert_error(client.post(f"/api/orders/{oid}/pay", json={"card_number": GOOD_CARD}, headers=h),
                     401, "unauthenticated")
        assert_error(client.post(f"/api/orders/{oid}/cancel", headers=h), 401, "unauthenticated")

    # Nothing changed.
    assert get_order(client, b_tok, oid).json() == order
    assert ledger_rows(oid) == []

    # The buyer can pay; a member who buys acts as the buyer.
    assert pay_order(client, b_tok, oid).status_code == 200
    s_order = create_order(client, s_tok, ev["id"], lines((tt, 1)))["order"]
    assert pay_order(client, s_tok, s_order["id"]).status_code == 200
    o_order = create_order(client, o_tok, ev["id"], lines((tt, 1)))["order"]
    assert_error(cancel_order(client, s_tok, o_order["id"]), 403, "forbidden")
    r = cancel_order(client, o_tok, o_order["id"])
    assert r.status_code == 200 and r.json()["order"]["status"] == "cancelled", r.text
    b2 = create_order(client, b_tok, ev["id"], lines((tt, 1)))["order"]
    assert_error(cancel_order(client, x_tok, b2["id"]), 404, "not_found")
    assert cancel_order(client, b_tok, b2["id"]).status_code == 200


# --------------------------------------------------------------------------
# D23
# --------------------------------------------------------------------------

def test_order_view_perms(client):
    owner, o_tok, org = owner_with_org(client)
    staff, s_tok = new_member(client, o_tok, org["id"], "staff")
    ev, (tt,) = sale_event(client, o_tok, org["id"], [{"price_cents": 1000, "quantity": 20}])
    buyer, b_tok = register_user(client)
    _, other_buyer_tok = register_user(client)
    create_order(client, other_buyer_tok, ev["id"], lines((tt, 1)))
    _, x_tok, org_x = owner_with_org(client)
    _, xs_tok = new_member(client, x_tok, org_x["id"], "staff")

    created = create_order(client, b_tok, ev["id"], lines((tt, 2)))
    oid = created["order"]["id"]
    for tok in (b_tok, o_tok, s_tok):
        r = get_order(client, tok, oid)
        assert r.status_code == 200, r.text
        assert r.json() == created

    unknown = get_order(client, x_tok, random_id())
    assert_error(unknown, 404, "not_found")
    for tok in (x_tok, xs_tok, other_buyer_tok):
        r = get_order(client, tok, oid)
        assert_error(r, 404, "not_found")
        assert r.json() == unknown.json()
    for bad in ("not-an-id", "1", "00000000-0000-0000-0000-000000000000"):
        assert_error(get_order(client, b_tok, bad), 404, "not_found")
    assert_error(get_order(client, None, oid), 401, "unauthenticated")
    assert_error(get_order(client, "junk-token", random_id()), 401, "unauthenticated")

    # After payment, members see the same tickets (with codes) as the buyer.
    paid = pay_order(client, b_tok, oid).json()
    for tok in (b_tok, o_tok, s_tok):
        assert get_order(client, tok, oid).json() == paid

    # Losing membership loses visibility.
    d = client.delete(f"/api/orgs/{org['id']}/members/{staff['id']}", headers=auth(o_tok))
    assert d.status_code == 204, d.text
    assert_error(get_order(client, s_tok, oid), 404, "not_found")


# --------------------------------------------------------------------------
# D24
# --------------------------------------------------------------------------

def test_order_lists(client):
    owner, o_tok, org = owner_with_org(client)
    staff, s_tok = new_member(client, o_tok, org["id"], "staff")
    e1, (t1,) = sale_event(client, o_tok, org["id"], [{"price_cents": 1000, "quantity": 20}])
    e2, (t2,) = sale_event(client, o_tok, org["id"], [{"price_cents": 500, "quantity": 20}])
    e_free, (tf,) = sale_event(client, o_tok, org["id"], [{"price_cents": 0, "quantity": 20}])
    _, x_tok, org_x = owner_with_org(client)
    e3, (t3,) = sale_event(client, x_tok, org_x["id"], [{"price_cents": 300, "quantity": 20}])
    u1, u1_tok = register_user(client)
    u2, u2_tok = register_user(client)
    _, nobody_tok = register_user(client)

    o1 = create_order(client, u1_tok, e1["id"], lines((t1, 1)))
    o2 = paid_order(client, u1_tok, e2["id"], lines((t2, 2)))
    o3 = create_order(client, u1_tok, e3["id"], lines((t3, 1)))
    assert cancel_order(client, u1_tok, o3["order"]["id"]).status_code == 200
    o4 = create_order(client, u2_tok, e_free["id"], lines((tf, 3)))
    o5 = create_order(client, u1_tok, e1["id"], lines((t1, 2)))
    backdate_order(o5["order"]["id"])
    _poll(lambda: (lambda s: (s == "expired", s))(get_order(client, u1_tok, o5["order"]["id"]).json()["order"]["status"]))

    def current(tok, o):
        return get_order(client, tok, o["order"]["id"]).json()["order"]

    # /me/orders: the caller's orders of every status, oldest first, as order objects.
    mine = _me_orders(client, u1_tok)
    assert [o["id"] for o in mine] == [o["order"]["id"] for o in (o1, o2, o3, o5)]
    assert [o["status"] for o in mine] == ["pending", "paid", "cancelled", "expired"]
    for item, o in zip(mine, (o1, o2, o3, o5)):
        assert_order_shape(item, user_id=u1["id"])
        assert item == current(u1_tok, o)
    assert [o["id"] for o in _me_orders(client, u2_tok)] == [o4["order"]["id"]]
    assert _me_orders(client, o_tok) == []
    assert _me_orders(client, nobody_tok) == []

    # /me/tickets: tickets whose holder is the caller, oldest first.
    t_u1 = _me_tickets(client, u1_tok)
    assert [t["id"] for t in t_u1] == [t["id"] for t in o2["tickets"]]
    for t in t_u1:
        assert_ticket_shape(t, order_id=o2["order"]["id"], holder=u1)
    assert t_u1 == o2["tickets"]
    t_u2 = _me_tickets(client, u2_tok)
    assert t_u2 == o4["tickets"] and len(t_u2) == 3
    assert _me_tickets(client, o_tok) == []
    assert _me_tickets(client, nobody_tok) == []

    # /orgs/{id}/orders: every order on the org's events, for owner and staff.
    expected = [o["order"]["id"] for o in (o1, o2, o4, o5)]
    for tok in (o_tok, s_tok):
        items = _org_orders(client, tok, org["id"])
        assert [o["id"] for o in items] == expected
        for item in items:
            assert_order_shape(item)
        assert items[0] == current(u1_tok, o1)
    assert [o["id"] for o in _org_orders(client, x_tok, org_x["id"])] == [o3["order"]["id"]]
    for tok in (u1_tok, u2_tok, x_tok, nobody_tok):
        assert_error(client.get(f"/api/orgs/{org['id']}/orders", headers=auth(tok)), 404, "not_found")
    assert_error(client.get(f"/api/orgs/{random_id()}/orders", headers=auth(o_tok)), 404, "not_found")
    for path in ("/api/me/orders", "/api/me/tickets", f"/api/orgs/{org['id']}/orders"):
        assert_error(client.get(path), 401, "unauthenticated")
        assert_error(client.get(path, headers=auth("junk")), 401, "unauthenticated")


# --------------------------------------------------------------------------
# D25
# --------------------------------------------------------------------------

def test_ticket_code_holder(client):
    _, tok, org = owner_with_org(client)
    ev, (paid_tt, free_tt) = sale_event(client, tok, org["id"], [
        {"name": "Paid", "price_cents": 100, "quantity": 100, "max_per_order": 20},
        {"name": "Free", "price_cents": 0, "quantity": 100, "max_per_order": 20},
    ])
    buyer, b_tok = register_user(client, name="Ada Holder")
    tickets = []
    tickets += paid_order(client, b_tok, ev["id"], lines((paid_tt, 15)))["tickets"]
    tickets += create_order(client, b_tok, ev["id"], lines((free_tt, 15)))["tickets"]
    buyer2, b2_tok = register_user(client)
    tickets2 = paid_order(client, b2_tok, ev["id"], lines((paid_tt, 5)))["tickets"]
    assert len(tickets) == 30

    for t in tickets:
        assert_ticket_shape(t, holder=buyer)
        assert t["holder_name"] == "Ada Holder"
    for t in tickets2:
        assert_ticket_shape(t, holder=buyer2)

    codes = [t["code"] for t in tickets + tickets2]
    assert len(set(codes)) == len(codes)
    for code in codes:
        assert CODE_RE.match(code), code
        # At least 128 bits: 22 base64url chars, or 32 if only hex digits are used.
        if all(ch in "0123456789abcdefABCDEF" for ch in code):
            assert len(code) >= 32, code
    # Not sequential or derived from ids: no long shared prefixes, ids not embedded.
    srt = sorted(codes)
    for x, y in zip(srt, srt[1:]):
        assert len(os.path.commonprefix([x, y])) < 8, (x, y)
    for t in tickets + tickets2:
        for ident in (t["id"], t["order_id"], t["id"].replace("-", "")):
            assert ident not in t["code"]


# --------------------------------------------------------------------------
# E14
# --------------------------------------------------------------------------

def test_sales_window(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    now = _now()
    day_ago, day_ahead = _iso(now - timedelta(days=1)), _iso(now + timedelta(days=1))
    ev, (not_yet, ended, open_, no_window, start_only) = sale_event(client, tok, oid, [
        {"name": "Not yet", "quantity": 5, "sales_start": day_ahead},
        {"name": "Ended", "quantity": 5, "sales_end": day_ago},
        {"name": "Open", "quantity": 5, "sales_start": day_ago, "sales_end": day_ahead},
        {"name": "No window", "quantity": 5},
        {"name": "Start only", "quantity": 5, "sales_start": day_ago},
    ])
    _, b_tok = register_user(client)
    eid = ev["id"]

    assert_error(post_order(client, b_tok, eid, lines((not_yet, 1))), 409, "sales_closed")
    assert_error(post_order(client, b_tok, eid, lines((ended, 1))), 409, "sales_closed")
    assert_error(post_order(client, b_tok, eid, lines((not_yet, 6))), 409, "sales_closed")  # before sold_out
    for tt in (open_, no_window, start_only):
        create_order(client, b_tok, eid, lines((tt, 1)))
    # One closed line closes the whole order; nothing is held on the open line.
    assert_error(post_order(client, b_tok, eid, lines((open_, 1), (not_yet, 1))), 409, "sales_closed")
    assert_error(post_order(client, b_tok, eid, lines((ended, 1), (no_window, 1))), 409, "sales_closed")
    assert public_remaining(client, eid) == {not_yet["id"]: 5, ended["id"]: 5, open_["id"]: 4,
                                             no_window["id"]: 4, start_only["id"]: 4}

    # Window edits take effect immediately.
    tt_path = f"/api/orgs/{oid}/events/{eid}/ticket-types"
    r = client.patch(f"{tt_path}/{not_yet['id']}", json={"sales_start": None}, headers=auth(tok))
    assert r.status_code == 200, r.text
    create_order(client, b_tok, eid, lines((not_yet, 1)))
    r = client.patch(f"{tt_path}/{open_['id']}", json={"sales_end": _iso(now - timedelta(hours=1))},
                     headers=auth(tok))
    assert r.status_code == 200, r.text
    assert_error(post_order(client, b_tok, eid, lines((open_, 1))), 409, "sales_closed")
    r = client.patch(f"{tt_path}/{ended['id']}", json={"sales_end": None}, headers=auth(tok))
    assert r.status_code == 200, r.text
    create_order(client, b_tok, eid, lines((ended, 1)))

    # Sales close when the event starts, even without a window (or with an open one).
    started, (s1, s2) = sale_event(client, tok, oid, [
        {"name": "No window", "quantity": 5},
        {"name": "Window open", "quantity": 5, "sales_start": day_ago, "sales_end": day_ahead},
    ], timezone="America/Toronto", starts_at_local="2021-03-01T10:00", ends_at_local="2021-03-01T12:00")
    assert started["status"] == "published"
    assert_error(post_order(client, b_tok, started["id"], lines((s1, 1))), 409, "sales_closed")
    assert_error(post_order(client, b_tok, started["id"], lines((s2, 1))), 409, "sales_closed")
    assert public_remaining(client, started["id"]) == {s1["id"]: 5, s2["id"]: 5}


# --------------------------------------------------------------------------
# E15 (P2 part)
# --------------------------------------------------------------------------

def test_remaining_held_and_sold(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    ev, (tt, free) = sale_event(client, tok, oid, [
        {"name": "Paid", "price_cents": 1000, "quantity": 10},
        {"name": "Free", "price_cents": 0, "quantity": 4},
    ])
    _, b_tok = register_user(client)
    eid = ev["id"]

    def check(paid_rem, free_rem):
        want = {tt["id"]: paid_rem, free["id"]: free_rem}
        assert public_remaining(client, eid) == want
        assert member_remaining(client, tok, oid, eid) == want

    check(10, 4)
    o1 = create_order(client, b_tok, eid, lines((tt, 3)))["order"]
    check(7, 4)
    o2 = create_order(client, b_tok, eid, lines((tt, 2)))["order"]
    check(5, 4)
    assert pay_order(client, b_tok, o1["id"]).status_code == 200      # held -> sold
    check(5, 4)
    assert pay_order(client, b_tok, o2["id"], DECLINED_CARD).status_code == 402
    check(5, 4)
    assert cancel_order(client, b_tok, o2["id"]).status_code == 200   # hold released
    check(7, 4)
    create_order(client, b_tok, eid, lines((free, 2)))                # free: sold at once
    check(7, 2)
    # A PATCH response reports the same remaining.
    r = client.patch(f"/api/orgs/{oid}/events/{eid}/ticket-types/{tt['id']}", json={"price_cents": 1100},
                     headers=auth(tok))
    assert r.status_code == 200 and r.json()["ticket_type"]["remaining"] == 7, r.text
    r = client.patch(f"/api/orgs/{oid}/events/{eid}/ticket-types/{tt['id']}", json={"quantity": 20},
                     headers=auth(tok))
    assert r.status_code == 200 and r.json()["ticket_type"]["remaining"] == 17, r.text
    check(17, 2)


# --------------------------------------------------------------------------
# E16
# --------------------------------------------------------------------------

def test_quantity_below_sold(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, tok, oid, "staff")
    ev, (tt,) = sale_event(client, tok, oid, [{"price_cents": 1000, "quantity": 10}])
    _, b_tok = register_user(client)
    eid = ev["id"]
    path = f"/api/orgs/{oid}/events/{eid}/ticket-types/{tt['id']}"

    paid_order(client, b_tok, eid, lines((tt, 3)))                         # sold 3
    pending = create_order(client, b_tok, eid, lines((tt, 2)))["order"]    # held 2

    for tok_ in (tok, s_tok):
        for q in (4, 1):
            assert_error(client.patch(path, json={"quantity": q}, headers=auth(tok_)), 409,
                         "quantity_below_sold")
    # Bad input is 400 first, even if it is also below sold.
    assert_error(client.patch(path, json={"quantity": 0}, headers=auth(tok)), 400, "validation_error")
    assert public_remaining(client, eid) == {tt["id"]: 5}

    r = client.patch(path, json={"quantity": 5}, headers=auth(tok))   # exactly sold + held
    assert r.status_code == 200, r.text
    assert (r.json()["ticket_type"]["quantity"], r.json()["ticket_type"]["remaining"]) == (5, 0)
    assert_error(post_order(client, b_tok, eid, lines((tt, 1))), 409, "sold_out")

    r = client.patch(path, json={"quantity": 6}, headers=auth(s_tok))
    assert r.status_code == 200 and r.json()["ticket_type"]["remaining"] == 1, r.text
    assert cancel_order(client, b_tok, pending["id"]).status_code == 200
    assert public_remaining(client, eid) == {tt["id"]: 3}
    r = client.patch(path, json={"quantity": 3}, headers=auth(tok))   # exactly sold
    assert r.status_code == 200 and r.json()["ticket_type"]["remaining"] == 0, r.text
    assert_error(client.patch(path, json={"quantity": 2}, headers=auth(tok)), 409, "quantity_below_sold")
    assert public_remaining(client, eid) == {tt["id"]: 0}
