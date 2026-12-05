"""Fees and tax contract (Addendum B section 2, slice PB1): FT1-FT9.

Shapes follow DECISIONS 89-93:
- ticket type gains `fee_cents`; event gains `tax_rate_bps` (also on public routes);
- order gains `subtotal_cents`, `discount_cents`, `fees_cents`, `tax_cents`; each item
  gains `unit_discount_cents`, `unit_fee_cents`, `unit_tax_cents` (`unit_price_cents`
  stays the pre-discount price);
- ticket gains `price_paid_cents`, `fee_cents`, `tax_cents`, `refunded_cents` (null
  unless void); ticket `price_cents` stays and equals `price_paid_cents`;
- ledger `summary` gains `fees_cents` and `tax_cents` (charged minus paid back).

The conftest key sets include the PB1 fields. This module adds its own PB1 shape
helpers that also check per-field values and the money identities, and that
tolerate (but do not require) fields from later Addendum B slices (`seated`, `seat`,
`transfer_count`, line `seats`).

Note (FT1): `null` for `fee_cents` / `tax_rate_bps` is 400 on create and PATCH
(strict types, DECISIONS 5 and 26); sending `fee_cents` on an event or
`tax_rate_bps` on a ticket type is an unknown field, 400 (DECISIONS 5).
Note (FT2): tax is rounded per ticket, not per line or per order, so two tickets
at 136.5 cents of tax each give 274, not 273 (spec: each ticket stores tax_cents,
order sums are sums over tickets).
Note (FT7): a free order voided by an event cancellation gets refunded_cents 0 on its
tickets and no refund ledger entry (DECISIONS 82, 87).
Note (FT8): the black-box form of "fees and tax charged and not refunded" used here
is: fee paid back for a void ticket = refunded_cents - price_paid_cents - tax_cents
(refund: price_paid + tax; event cancel: price_paid + fee + tax), and tax paid back
= tax_cents of every void ticket (DECISIONS 93).
"""

from __future__ import annotations

from conftest import (
    CODE_RE,
    DEFAULT_EVENT,
    DEFAULT_TICKET_TYPE,
    EVENT_KEYS,
    FUTURE_EVENT,
    LEDGER_PAGE_KEYS,
    ORDER_HOLD_SECONDS,
    ORDER_ITEM_KEYS,
    ORDER_KEYS,
    ORDER_STATUSES,
    TICKET_KEYS,
    TICKET_TYPE_KEYS,
    UUID4_RE,
    assert_error,
    assert_int,
    assert_json,
    assert_ledger_entry_shape,
    assert_refund_shape,
    assert_ts,
    auth,
    backdate_order,
    cancel_event,
    cancel_order,
    check_in,
    create_event,
    create_order,
    create_team,
    create_ticket_type,
    get_ledger,
    get_order,
    join,
    ledger_rows,
    lines,
    list_me_orders,
    list_me_tickets,
    new_member,
    owner_with_org,
    paid_order,
    pay_order,
    poll_until,
    post_order,
    post_refund,
    publish,
    random_id,
    reconcile_rows,
    refund_tickets,
    register_many,
    register_user,
    sale_event,
    staff_in_teams,
    waitlist_position,
    walk_pages,
)

# --------------------------------------------------------------------------
# PB1 shapes
# --------------------------------------------------------------------------

PB_TT_KEYS = TICKET_TYPE_KEYS | {"fee_cents"}
PB_EVENT_KEYS = EVENT_KEYS | {"tax_rate_bps"}
PB_ORDER_KEYS = ORDER_KEYS | {"subtotal_cents", "discount_cents", "fees_cents", "tax_cents"}
PB_ITEM_KEYS = ORDER_ITEM_KEYS | {"unit_discount_cents", "unit_fee_cents", "unit_tax_cents"}
PB_TICKET_KEYS = TICKET_KEYS | {"price_paid_cents", "fee_cents", "tax_cents", "refunded_cents"}
PB_SUMMARY_KEYS = {"gross_cents", "refunded_cents", "net_cents", "fees_cents", "tax_cents"}

# Fields added by later Addendum B slices (PB3 transfers, PB4 seats): allowed, not required.
LATER_TT_KEYS = {"seated"}
LATER_ITEM_KEYS = {"seats"}
LATER_TICKET_KEYS = {"seat", "transfer_count"}

MONEY_ORDER_FIELDS = ("subtotal_cents", "discount_cents", "fees_cents", "tax_cents", "total_cents")


def _keys(obj, required: set, later: set = frozenset(), what: str = "object") -> None:
    assert isinstance(obj, dict), f"{what} must be an object: {obj!r}"
    keys = set(obj.keys())
    missing = required - keys
    assert not missing, f"{what} is missing {sorted(missing)}: {obj!r}"
    extra = keys - required - set(later)
    assert not extra, f"{what} has unexpected keys {sorted(extra)}: {obj!r}"


def tax_of(base: int, bps: int) -> int:
    """base * bps / 10000 rounded to the nearest cent, halves up (non-negative base)."""
    return (2 * base * bps + 10_000) // 20_000


def _assert_tt(tt, fee: int | None = None, price: int | None = None) -> dict:
    _keys(tt, PB_TT_KEYS, LATER_TT_KEYS, "ticket type")
    for k in ("price_cents", "fee_cents", "quantity", "max_per_order", "remaining"):
        assert_int(tt[k], k)
    assert_ts(tt["created_at"])
    if fee is not None:
        assert tt["fee_cents"] == fee, tt
    if price is not None:
        assert tt["price_cents"] == price, tt
    return tt


def _assert_event(ev, tax: int | None = None) -> dict:
    _keys(ev, PB_EVENT_KEYS, set(), "event")
    assert_int(ev["tax_rate_bps"], "tax_rate_bps")
    assert_ts(ev["starts_at"])
    assert_ts(ev["created_at"])
    if tax is not None:
        assert ev["tax_rate_bps"] == tax, ev
    return ev


def _item(tt, quantity: int, price: int, fee: int, tax: int, discount: int = 0) -> dict:
    return {"ticket_type_id": tt["id"] if isinstance(tt, dict) else tt, "quantity": quantity,
            "unit_price_cents": price, "unit_discount_cents": discount,
            "unit_fee_cents": fee, "unit_tax_cents": tax, "seats": None}


def _assert_order(order, status: str | None = None, items: list | None = None,
                  money: tuple | None = None) -> dict:
    """PB1 order shape; every money field is the sum over items; total identity holds.

    money = (subtotal, discount, fees, tax, total).
    """
    _keys(order, PB_ORDER_KEYS, set(), "order")
    assert UUID4_RE.match(order["id"]), order
    assert order["status"] in ORDER_STATUSES, order
    for k in MONEY_ORDER_FIELDS:
        assert_int(order[k], k)
        assert order[k] >= 0, (k, order)
    assert isinstance(order["items"], list) and order["items"], order
    for it in order["items"]:
        _keys(it, PB_ITEM_KEYS, LATER_ITEM_KEYS, "order item")
        for k in PB_ITEM_KEYS - {"ticket_type_id", "seats"}:
            assert_int(it[k], k)
    its = order["items"]
    assert order["subtotal_cents"] == sum(i["quantity"] * i["unit_price_cents"] for i in its), order
    assert order["discount_cents"] == sum(i["quantity"] * i["unit_discount_cents"] for i in its), order
    assert order["fees_cents"] == sum(i["quantity"] * i["unit_fee_cents"] for i in its), order
    assert order["tax_cents"] == sum(i["quantity"] * i["unit_tax_cents"] for i in its), order
    assert order["total_cents"] == (order["subtotal_cents"] - order["discount_cents"]
                                    + order["fees_cents"] + order["tax_cents"]), order
    for k in ("expires_at", "paid_at"):
        if order[k] is not None:
            assert_ts(order[k])
    assert_ts(order["created_at"])
    if status is not None:
        assert order["status"] == status, order
    if items is not None:
        assert order["items"] == items, (order["items"], items)
    if money is not None:
        assert tuple(order[k] for k in MONEY_ORDER_FIELDS) == tuple(money), (
            {k: order[k] for k in MONEY_ORDER_FIELDS}, money)
    return order


def _assert_ticket(t, price: int | None = None, fee: int | None = None, tax: int | None = None,
                   refunded: int | None | type(...) = ..., status: str | None = None) -> dict:
    _keys(t, PB_TICKET_KEYS, LATER_TICKET_KEYS, "ticket")
    assert UUID4_RE.match(t["id"]), t
    assert isinstance(t["code"], str) and CODE_RE.match(t["code"]), t
    for k in ("price_cents", "price_paid_cents", "fee_cents", "tax_cents"):
        assert_int(t[k], k)
    assert t["price_cents"] == t["price_paid_cents"], t          # DECISIONS 89
    assert t["status"] in ("valid", "void", "checked_in"), t
    if t["status"] == "void":
        assert_int(t["refunded_cents"], "refunded_cents")
    else:
        assert t["refunded_cents"] is None, t
    assert_ts(t["created_at"])
    if price is not None:
        assert t["price_paid_cents"] == price, t
    if fee is not None:
        assert t["fee_cents"] == fee, t
    if tax is not None:
        assert t["tax_cents"] == tax, t
    if refunded is not ...:
        assert t["refunded_cents"] == refunded, t
    if status is not None:
        assert t["status"] == status, t
    return t


def _assert_tickets_sum_to_order(order, tickets) -> None:
    """For a fully issued order: the order's money fields are sums over its tickets."""
    assert len(tickets) == sum(i["quantity"] for i in order["items"]), (order, tickets)
    disc = sum(next(i for i in order["items"] if i["ticket_type_id"] == t["ticket_type_id"])
               ["unit_price_cents"] - t["price_paid_cents"] for t in tickets)
    assert order["discount_cents"] == disc, order
    assert order["fees_cents"] == sum(t["fee_cents"] for t in tickets), order
    assert order["tax_cents"] == sum(t["tax_cents"] for t in tickets), order
    assert order["total_cents"] == sum(t["price_paid_cents"] + t["fee_cents"] + t["tax_cents"]
                                       for t in tickets), order


def _order_body(client, tok, order_id) -> dict:
    r = get_order(client, tok, order_id)
    assert r.status_code == 200, f"GET order: {r.status_code} {r.text}"
    body = r.json()
    assert set(body.keys()) == {"order", "tickets"}, body
    return body


def _ledger(client, tok, org_id, limit: int = 100) -> tuple[list[dict], dict]:
    """Walk the ledger; PB1 summary shape; summary identical on every page."""
    pages, cursor = [], None
    for _ in range(1000):
        q = {"limit": limit}
        if cursor is not None:
            q["cursor"] = cursor
        r = get_ledger(client, tok, org_id, **q)
        assert r.status_code == 200, f"ledger: {r.status_code} {r.text[:500]}"
        assert_json(r)
        body = r.json()
        assert set(body.keys()) == LEDGER_PAGE_KEYS, body
        for e in body["items"]:
            assert_ledger_entry_shape(e)
        s = body["summary"]
        assert isinstance(s, dict) and set(s.keys()) == PB_SUMMARY_KEYS, f"summary keys: {s!r}"
        for k in PB_SUMMARY_KEYS:
            assert_int(s[k], k)
        assert s["net_cents"] == s["gross_cents"] - s["refunded_cents"], s
        pages.append(body)
        cursor = body["next_cursor"]
        if cursor is None:
            break
    else:
        raise AssertionError("ledger pagination did not terminate")
    summaries = [p["summary"] for p in pages]
    assert all(s == summaries[0] for s in summaries), f"summary changed between pages: {summaries}"
    return [e for p in pages for e in p["items"]], summaries[0]


def _summary(gross: int, refunded: int, fees: int, tax: int) -> dict:
    return {"gross_cents": gross, "refunded_cents": refunded, "net_cents": gross - refunded,
            "fees_cents": fees, "tax_cents": tax}


def _ev_path(org_id, event_id=""):
    base = f"/api/orgs/{org_id}/events"
    return f"{base}/{event_id}" if event_id else base


def _tt_path(org_id, event_id, tt_id=""):
    base = f"/api/orgs/{org_id}/events/{event_id}/ticket-types"
    return f"{base}/{tt_id}" if tt_id else base


def _patch_event(client, tok, org_id, event_id, body):
    return client.patch(_ev_path(org_id, event_id), json=body, headers=auth(tok))


def _patch_tt(client, tok, org_id, event_id, tt_id, body):
    return client.patch(_tt_path(org_id, event_id, tt_id), json=body, headers=auth(tok))


def _public_detail(client, event_id) -> dict:
    r = client.get(f"/api/events/{event_id}")
    assert r.status_code == 200, f"public detail: {r.status_code} {r.text}"
    body = r.json()
    assert set(body.keys()) == {"event", "ticket_types"}, body
    return body


def _promoted_order(client, tok) -> dict:
    orders = list_me_orders(client, tok)
    assert len(orders) == 1, orders
    return orders[0]


# --------------------------------------------------------------------------
# FT1
# --------------------------------------------------------------------------

def test_fee_tax_fields(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, tok, oid, "staff")
    _, x_tok = register_user(client)

    # --- Event tax_rate_bps: default 0, bounds 0..2500, strict integer.
    ev0 = create_event(client, tok, oid, **FUTURE_EVENT)
    _assert_event(ev0, tax=0)
    for bps in (0, 1, 1300, 2500):
        r = client.post(_ev_path(oid), json={**DEFAULT_EVENT, **FUTURE_EVENT, "tax_rate_bps": bps},
                        headers=auth(tok))
        assert r.status_code == 201, f"tax {bps}: {r.status_code} {r.text}"
        assert set(r.json().keys()) == {"event"}
        _assert_event(r.json()["event"], tax=bps)
    for bad in (-1, 2501, 10_000, 1.5, 1300.0, "1300", True, None, [1300], {"bps": 1}):
        r = client.post(_ev_path(oid), json={**DEFAULT_EVENT, **FUTURE_EVENT, "tax_rate_bps": bad},
                        headers=auth(tok))
        assert_error(r, 400, "validation_error")
    # fee_cents is not an event field.
    r = client.post(_ev_path(oid), json={**DEFAULT_EVENT, "fee_cents": 100}, headers=auth(tok))
    assert_error(r, 400, "validation_error")

    # Staff can set it; the member detail and the org list show it.
    ev = create_event(client, s_tok, oid, **FUTURE_EVENT, tax_rate_bps=500)
    _assert_event(ev, tax=500)
    eid = ev["id"]
    r = client.get(_ev_path(oid, eid), headers=auth(tok))
    assert r.status_code == 200, r.text
    _assert_event(r.json()["event"], tax=500)
    org_events = {e["id"]: e for p in walk_pages(client, _ev_path(oid), headers=auth(tok), limit=100)
                  for e in p["items"]}
    _assert_event(org_events[eid], tax=500)
    _assert_event(org_events[ev0["id"]], tax=0)

    # PATCH: only the field sent changes; bounds apply; a bad value changes nothing.
    r = _patch_event(client, tok, oid, eid, {"tax_rate_bps": 2500})
    assert r.status_code == 200, r.text
    assert set(r.json().keys()) == {"event"}
    assert r.json()["event"] == {**ev, "tax_rate_bps": 2500}
    for bad in (-1, 2501, 1.5, "0", False, None):
        assert_error(_patch_event(client, tok, oid, eid, {"tax_rate_bps": bad}), 400, "validation_error")
    assert_error(_patch_event(client, tok, oid, eid, {"fee_cents": 1}), 400, "validation_error")
    r = _patch_event(client, s_tok, oid, eid, {"title": "Renamed"})
    assert r.status_code == 200, r.text
    _assert_event(r.json()["event"], tax=2500)
    r = _patch_event(client, s_tok, oid, eid, {"tax_rate_bps": 0})
    assert r.status_code == 200, r.text
    _assert_event(r.json()["event"], tax=0)
    assert_error(_patch_event(client, x_tok, oid, eid, {"tax_rate_bps": 100}), 404, "not_found")
    assert_error(client.patch(_ev_path(oid, eid), json={"tax_rate_bps": 100}), 401, "unauthenticated")

    # --- Ticket type fee_cents: default 0, bounds 0..100,000,000, strict integer.
    tt = create_ticket_type(client, tok, oid, eid, name="Default fee", price_cents=1000, quantity=10)
    _assert_tt(tt, fee=0, price=1000)
    for fee in (0, 1, 100_000_000):
        r = client.post(_tt_path(oid, eid), json={**DEFAULT_TICKET_TYPE, "fee_cents": fee},
                        headers=auth(tok))
        assert r.status_code == 201, f"fee {fee}: {r.status_code} {r.text}"
        assert set(r.json().keys()) == {"ticket_type"}
        _assert_tt(r.json()["ticket_type"], fee=fee)
    for bad in (-1, 100_000_001, 1.5, 50.0, "50", True, None, [50], {"c": 1}):
        r = client.post(_tt_path(oid, eid), json={**DEFAULT_TICKET_TYPE, "fee_cents": bad},
                        headers=auth(tok))
        assert_error(r, 400, "validation_error")
    # tax_rate_bps is not a ticket type field.
    r = client.post(_tt_path(oid, eid), json={**DEFAULT_TICKET_TYPE, "tax_rate_bps": 100},
                    headers=auth(tok))
    assert_error(r, 400, "validation_error")
    staff_tt = create_ticket_type(client, s_tok, oid, eid, name="Staff fee", price_cents=0,
                                  quantity=5, fee_cents=75)
    _assert_tt(staff_tt, fee=75, price=0)

    # PATCH fee_cents: only the field sent changes; bounds apply.
    r = _patch_tt(client, tok, oid, eid, tt["id"], {"fee_cents": 250})
    assert r.status_code == 200, r.text
    assert set(r.json().keys()) == {"ticket_type"}
    assert r.json()["ticket_type"] == {**tt, "fee_cents": 250}
    for bad in (-1, 100_000_001, 2.5, "1", True, None):
        assert_error(_patch_tt(client, tok, oid, eid, tt["id"], {"fee_cents": bad}), 400, "validation_error")
    assert_error(_patch_tt(client, tok, oid, eid, tt["id"], {"tax_rate_bps": 10}), 400, "validation_error")
    r = _patch_tt(client, s_tok, oid, eid, tt["id"], {"price_cents": 1200})
    assert r.status_code == 200, r.text
    assert r.json()["ticket_type"] == {**tt, "fee_cents": 250, "price_cents": 1200}
    r = _patch_tt(client, s_tok, oid, eid, tt["id"], {"fee_cents": 100_000_000})
    assert r.status_code == 200, r.text
    _assert_tt(r.json()["ticket_type"], fee=100_000_000, price=1200)
    r = _patch_tt(client, tok, oid, eid, tt["id"], {"fee_cents": 40})
    assert r.status_code == 200, r.text
    assert_error(_patch_tt(client, x_tok, oid, eid, tt["id"], {"fee_cents": 1}), 404, "not_found")

    # Member detail lists fee_cents on every ticket type.
    r = client.get(_ev_path(oid, eid), headers=auth(s_tok))
    assert r.status_code == 200, r.text
    fees = {t["id"]: _assert_tt(t)["fee_cents"] for t in r.json()["ticket_types"]}
    assert fees[tt["id"]] == 40 and fees[staff_tt["id"]] == 75

    # --- Public routes: event tax_rate_bps and ticket type fee_cents are visible.
    assert_error(client.get(f"/api/events/{eid}"), 404, "not_found")      # still a draft
    assert _patch_event(client, tok, oid, eid, {"tax_rate_bps": 1300}).status_code == 200
    publish(client, tok, oid, eid)
    pub = _public_detail(client, eid)
    _assert_event(pub["event"], tax=1300)
    pub_fees = {t["id"]: _assert_tt(t)["fee_cents"] for t in pub["ticket_types"]}
    assert pub_fees[tt["id"]] == 40 and pub_fees[staff_tt["id"]] == 75
    listed = [e for p in walk_pages(client, "/api/events", params={"org": org["slug"]}, limit=100)
              for e in p["items"]]
    assert [e["id"] for e in listed] == [eid]
    _assert_event(listed[0], tax=1300)
    # Changes show up publicly at once (no auth header needed).
    assert _patch_event(client, tok, oid, eid, {"tax_rate_bps": 700}).status_code == 200
    assert _patch_tt(client, tok, oid, eid, staff_tt["id"], {"fee_cents": 0}).status_code == 200
    pub = _public_detail(client, eid)
    assert pub["event"]["tax_rate_bps"] == 700
    assert {t["id"]: t["fee_cents"] for t in pub["ticket_types"]}[staff_tt["id"]] == 0

    # --- Cancelled event: 400 still comes first, then event_cancelled.
    assert cancel_event(client, tok, oid, eid).status_code == 200
    assert_error(_patch_event(client, tok, oid, eid, {"tax_rate_bps": 5000}), 400, "validation_error")
    assert_error(_patch_event(client, tok, oid, eid, {"tax_rate_bps": 100}), 409, "event_cancelled")
    assert_error(_patch_tt(client, tok, oid, eid, tt["id"], {"fee_cents": -5}), 400, "validation_error")
    assert_error(_patch_tt(client, tok, oid, eid, tt["id"], {"fee_cents": 5}), 409, "event_cancelled")
    r = client.get(_ev_path(oid, eid), headers=auth(tok))
    assert r.json()["event"]["tax_rate_bps"] == 700


# --------------------------------------------------------------------------
# FT2
# --------------------------------------------------------------------------

def test_ticket_pricing_rounding(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    buyer, b_tok = register_user(client)

    # 13 %: exact halves round up; other fractions go to the nearest cent.
    ev13, (A, B, C, D, E) = sale_event(client, tok, oid, [
        {"name": "Half", "price_cents": 1000, "fee_cents": 50, "quantity": 10},   # 1050 * .13 = 136.5 -> 137
        {"name": "Down", "price_cents": 1001, "quantity": 10},                    # 1001 * .13 = 130.13 -> 130
        {"name": "Down49", "price_cents": 73, "quantity": 10},                    # 73 * .13 = 9.49 -> 9
        {"name": "Up51", "price_cents": 27, "quantity": 10},                      # 27 * .13 = 3.51 -> 4
        {"name": "Exact", "price_cents": 999, "fee_cents": 1, "quantity": 10},    # 1000 * .13 = 130
    ], tax_rate_bps=1300)
    # 0.01 %: 0.5 -> 1 (banker's rounding would give 0), 0.4999 -> 0.
    ev1, (F, G) = sale_event(client, tok, oid, [
        {"name": "HalfCent", "price_cents": 4999, "fee_cents": 1, "quantity": 5},  # 5000 * .0001 = 0.5 -> 1
        {"name": "Under", "price_cents": 4999, "quantity": 5},                     # 0.4999 -> 0
    ], tax_rate_bps=1)
    # 25 %: price 1 + fee 1 = 2 -> 0.5 -> 1; fee-only 2 -> 0.5 -> 1; 6 -> 1.5 -> 2.
    ev25, (H, J, K) = sale_event(client, tok, oid, [
        {"name": "Tiny", "price_cents": 1, "fee_cents": 1, "quantity": 5},
        {"name": "FeeOnly", "price_cents": 0, "fee_cents": 2, "quantity": 5},
        {"name": "OneAndHalf", "price_cents": 6, "quantity": 5},
    ], tax_rate_bps=2500)

    cases = [
        (ev13, A, 1000, 50, 137), (ev13, B, 1001, 0, 130), (ev13, C, 73, 0, 9),
        (ev13, D, 27, 0, 4), (ev13, E, 999, 1, 130),
        (ev1, F, 4999, 1, 1), (ev1, G, 4999, 0, 0),
        (ev25, H, 1, 1, 1), (ev25, J, 0, 2, 1), (ev25, K, 6, 0, 2),
    ]
    for ev, tt, price, fee, tax in cases:
        assert tax_of(price + fee, ev["tax_rate_bps"]) == tax  # self-check of the expectation
        created = create_order(client, b_tok, ev["id"], lines((tt, 1)))
        order = _assert_order(created["order"], status="pending",
                              items=[_item(tt, 1, price, fee, tax)],
                              money=(price, 0, fee, tax, price + fee + tax))
        assert created["tickets"] == []
        r = pay_order(client, b_tok, order["id"])
        assert r.status_code == 200, f"{tt['name']}: {r.status_code} {r.text}"
        body = r.json()
        _assert_order(body["order"], status="paid", items=order["items"],
                      money=(price, 0, fee, tax, price + fee + tax))
        assert len(body["tickets"]) == 1
        t = _assert_ticket(body["tickets"][0], price=price, fee=fee, tax=tax, refunded=None, status="valid")
        assert t["price_cents"] == price and t["ticket_type_id"] == tt["id"]
        assert t["holder_email"] == buyer["email"]
        # GET returns the same stored values.
        assert _order_body(client, b_tok, order["id"]) == body
        assert ledger_rows(order["id"]) == [("payment", price + fee + tax)]

    # Per ticket, not per line: 3 tickets at 136.5 tax each are 3 * 137 = 411, not 410 (409.5 -> 410).
    paid = paid_order(client, b_tok, ev13["id"], lines((A, 3)))
    _assert_order(paid["order"], status="paid", items=[_item(A, 3, 1000, 50, 137)],
                  money=(3000, 0, 150, 411, 3561))
    for t in paid["tickets"]:
        _assert_ticket(t, price=1000, fee=50, tax=137, refunded=None, status="valid")
    _assert_tickets_sum_to_order(paid["order"], paid["tickets"])

    # The buyer's ticket list carries the same priced fields.
    mine = {t["id"]: t for t in list_me_tickets(client, b_tok)}
    assert len(mine) == len(cases) + 3
    for t in paid["tickets"]:
        assert mine[t["id"]] == t


# --------------------------------------------------------------------------
# FT3
# --------------------------------------------------------------------------

def test_order_totals(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    buyer, b_tok = register_user(client)
    ev, (A, B, C, N) = sale_event(client, tok, oid, [
        {"name": "A", "price_cents": 1000, "fee_cents": 50, "quantity": 20},   # tax 137 each
        {"name": "B", "price_cents": 1001, "quantity": 20},                    # tax 130 each
        {"name": "C", "price_cents": 0, "fee_cents": 200, "quantity": 20},     # tax 26 each
        {"name": "Unused", "price_cents": 5000, "fee_cents": 500, "quantity": 20},
    ], tax_rate_bps=1300)
    eid = ev["id"]

    # Lines split and out of order are merged; items come back in ticket type creation order.
    want_items = [_item(A, 2, 1000, 50, 137), _item(B, 3, 1001, 0, 130), _item(C, 1, 0, 200, 26)]
    # subtotal 2000 + 3003 + 0; fees 100 + 0 + 200; tax 274 + 390 + 26
    want_money = (5003, 0, 300, 690, 5993)
    r = post_order(client, b_tok, eid, lines((C, 1), (A, 1), (B, 2), (A, 1), (B, 1)))
    assert r.status_code == 201, r.text
    assert_json(r)
    created = r.json()
    assert set(created.keys()) == {"order", "tickets"}
    order = _assert_order(created["order"], status="pending", items=want_items, money=want_money)
    assert created["tickets"] == []
    assert_ts(order["expires_at"])
    assert order["paid_at"] is None and order["card_last4"] is None

    # Every view of the pending order shows the same totals.
    assert _order_body(client, b_tok, order["id"]) == {"order": order, "tickets": []}
    assert [o for o in list_me_orders(client, b_tok) if o["id"] == order["id"]] == [order]
    org_orders = {o["id"]: o for p in walk_pages(client, f"/api/orgs/{oid}/orders", headers=auth(tok),
                                                  limit=100) for o in p["items"]}
    assert org_orders[order["id"]] == order

    # Paying keeps the totals; tickets carry the per-unit values and sum to the order.
    r = pay_order(client, b_tok, order["id"])
    assert r.status_code == 200, r.text
    paid = r.json()
    porder = _assert_order(paid["order"], status="paid", items=want_items, money=want_money)
    assert porder["card_last4"] == "4242"
    by_tt = {A["id"]: (1000, 50, 137), B["id"]: (1001, 0, 130), C["id"]: (0, 200, 26)}
    assert [t["ticket_type_id"] for t in paid["tickets"]].count(A["id"]) == 2
    assert [t["ticket_type_id"] for t in paid["tickets"]].count(B["id"]) == 3
    assert [t["ticket_type_id"] for t in paid["tickets"]].count(C["id"]) == 1
    for t in paid["tickets"]:
        p, f, x = by_tt[t["ticket_type_id"]]
        _assert_ticket(t, price=p, fee=f, tax=x, refunded=None, status="valid")
    _assert_tickets_sum_to_order(porder, paid["tickets"])
    assert ledger_rows(order["id"]) == [("payment", 5993)]
    assert _order_body(client, b_tok, order["id"]) == paid

    # No tax: total is price + fee.
    ev0, (P,) = sale_event(client, tok, oid, [{"price_cents": 1234, "fee_cents": 66, "quantity": 10}])
    assert ev0["tax_rate_bps"] == 0
    o0 = create_order(client, b_tok, ev0["id"], lines((P, 4)))["order"]
    _assert_order(o0, status="pending", items=[_item(P, 4, 1234, 66, 0)], money=(4936, 0, 264, 0, 5200))

    # No fee, no tax: totals degenerate to price * quantity with zero parts.
    ev00, (Q,) = sale_event(client, tok, oid, [{"price_cents": 700, "quantity": 10}])
    o00 = create_order(client, b_tok, ev00["id"], lines((Q, 3)))["order"]
    _assert_order(o00, status="pending", items=[_item(Q, 3, 700, 0, 0)], money=(2100, 0, 0, 0, 2100))


# --------------------------------------------------------------------------
# FT4
# --------------------------------------------------------------------------

def test_free_only_total_zero(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    buyer, b_tok = register_user(client)
    ev, (Z, FEE, ONE) = sale_event(client, tok, oid, [
        {"name": "Zero", "price_cents": 0, "fee_cents": 0, "quantity": 10},
        {"name": "FeeOnly", "price_cents": 0, "fee_cents": 100, "quantity": 10},    # 100 + 13 tax
        {"name": "OneCentFee", "price_cents": 0, "fee_cents": 1, "quantity": 10},   # 1 * .13 = 0.13 -> 0
    ], tax_rate_bps=1300)
    eid = ev["id"]

    # Price 0, fee 0, any tax rate: free, paid at once, tickets issued, no ledger entry.
    r = post_order(client, b_tok, eid, lines((Z, 2)))
    assert r.status_code == 201, r.text
    free = r.json()
    fo = _assert_order(free["order"], status="paid", items=[_item(Z, 2, 0, 0, 0)], money=(0, 0, 0, 0, 0))
    assert fo["expires_at"] is None and fo["card_last4"] is None
    assert_ts(fo["paid_at"])
    assert len(free["tickets"]) == 2
    for t in free["tickets"]:
        _assert_ticket(t, price=0, fee=0, tax=0, refunded=None, status="valid")
    assert ledger_rows(fo["id"]) == []
    assert_error(pay_order(client, b_tok, fo["id"]), 409, "invalid_order_state")

    # Price 0 with a fee is not free: pending, held, no tickets until paid.
    rem_before = _public_detail(client, eid)
    rem_before = {t["id"]: t["remaining"] for t in rem_before["ticket_types"]}
    r = post_order(client, b_tok, eid, lines((FEE, 1)))
    assert r.status_code == 201, r.text
    pend = r.json()
    po = _assert_order(pend["order"], status="pending", items=[_item(FEE, 1, 0, 100, 13)],
                       money=(0, 0, 100, 13, 113))
    assert pend["tickets"] == []
    assert po["paid_at"] is None
    held = (assert_ts(po["expires_at"]) - assert_ts(po["created_at"])).total_seconds()
    assert abs(held - ORDER_HOLD_SECONDS) <= 5, po
    rem = {t["id"]: t["remaining"] for t in _public_detail(client, eid)["ticket_types"]}
    assert rem[FEE["id"]] == rem_before[FEE["id"]] - 1
    assert ledger_rows(po["id"]) == []
    r = pay_order(client, b_tok, po["id"])
    assert r.status_code == 200, r.text
    _assert_order(r.json()["order"], status="paid", money=(0, 0, 100, 13, 113))
    (t,) = r.json()["tickets"]
    _assert_ticket(t, price=0, fee=100, tax=13, refunded=None, status="valid")
    assert ledger_rows(po["id"]) == [("payment", 113)]

    # A 1-cent fee whose tax rounds to 0 still makes a 1-cent pending order.
    one = create_order(client, b_tok, eid, lines((ONE, 1)))
    _assert_order(one["order"], status="pending", items=[_item(ONE, 1, 0, 1, 0)], money=(0, 0, 1, 0, 1))
    assert one["tickets"] == [] and one["order"]["expires_at"] is not None

    # Mixing a free line with a fee line: total above 0, so pending.
    mixed = create_order(client, b_tok, eid, lines((Z, 1), (FEE, 1)))
    _assert_order(mixed["order"], status="pending", money=(0, 0, 100, 13, 113))
    assert mixed["tickets"] == []

    # The maximum tax rate does not make a price-0 fee-0 ticket cost anything.
    ev_max, (Z2,) = sale_event(client, tok, oid, [{"price_cents": 0, "quantity": 5}], tax_rate_bps=2500)
    f2 = create_order(client, b_tok, ev_max["id"], lines((Z2, 3)))
    _assert_order(f2["order"], status="paid", items=[_item(Z2, 3, 0, 0, 0)], money=(0, 0, 0, 0, 0))
    assert len(f2["tickets"]) == 3
    assert ledger_rows(f2["order"]["id"]) == []

    # No tax, fee only: still pending.
    ev_nt, (FE,) = sale_event(client, tok, oid, [{"price_cents": 0, "fee_cents": 5, "quantity": 5}])
    nt = create_order(client, b_tok, ev_nt["id"], lines((FE, 2)))
    _assert_order(nt["order"], status="pending", money=(0, 0, 10, 0, 10))
    assert nt["tickets"] == []
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# FT5
# --------------------------------------------------------------------------

def test_pricing_snapshot(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    _, b_tok = register_user(client)
    ev, (T, Z) = sale_event(client, tok, oid, [
        {"name": "T", "price_cents": 1000, "fee_cents": 100, "quantity": 20},   # 1100 * .10 = 110
        {"name": "Z", "price_cents": 0, "fee_cents": 0, "quantity": 20},
    ], tax_rate_bps=1000)
    eid = ev["id"]
    old_items = [_item(T, 2, 1000, 100, 110)]
    old_money = (2000, 0, 200, 220, 2420)

    pending = create_order(client, b_tok, eid, lines((T, 2)))
    _assert_order(pending["order"], status="pending", items=old_items, money=old_money)
    paid_before = paid_order(client, b_tok, eid, lines((T, 1)))
    _assert_order(paid_before["order"], status="paid", money=(1000, 0, 100, 110, 1210))
    free_before = create_order(client, b_tok, eid, lines((Z, 1)))
    assert free_before["order"]["status"] == "paid"

    # Change everything that feeds the price.
    r = _patch_tt(client, tok, oid, eid, T["id"], {"price_cents": 5000, "fee_cents": 700})
    assert r.status_code == 200, r.text
    _assert_tt(r.json()["ticket_type"], fee=700, price=5000)
    r = _patch_tt(client, tok, oid, eid, Z["id"], {"fee_cents": 300})
    assert r.status_code == 200, r.text
    r = _patch_event(client, tok, oid, eid, {"tax_rate_bps": 2500})
    assert r.status_code == 200, r.text
    _assert_event(r.json()["event"], tax=2500)

    # Existing orders are untouched: pending, paid and free.
    assert _order_body(client, b_tok, pending["order"]["id"]) == {"order": pending["order"], "tickets": []}
    assert _order_body(client, b_tok, paid_before["order"]["id"]) == paid_before
    assert _order_body(client, b_tok, free_before["order"]["id"]) == free_before

    # Paying the pending order uses the prices fixed at creation.
    r = pay_order(client, b_tok, pending["order"]["id"])
    assert r.status_code == 200, r.text
    body = r.json()
    _assert_order(body["order"], status="paid", items=old_items, money=old_money)
    assert len(body["tickets"]) == 2
    for t in body["tickets"]:
        _assert_ticket(t, price=1000, fee=100, tax=110, refunded=None, status="valid")
    assert ledger_rows(pending["order"]["id"]) == [("payment", 2420)]

    # A refund after the change uses the snapshot too: price_paid + tax = 1110.
    rf = refund_tickets(client, tok, oid, paid_before["order"]["id"], paid_before["tickets"])
    assert_refund_shape(rf["refund"], order_id=paid_before["order"]["id"], amount=1110)

    # New orders use the new values: 5700 * .25 = 1425; Z is now a fee order: 300 + 75.
    new = create_order(client, b_tok, eid, lines((T, 1), (Z, 1)))
    _assert_order(new["order"], status="pending",
                  items=[_item(T, 1, 5000, 700, 1425), _item(Z, 1, 0, 300, 75)],
                  money=(5000, 0, 1000, 1500, 7500))
    assert new["tickets"] == []

    # A tax change while an order is pending does not change it at pay time either.
    pend2 = create_order(client, b_tok, eid, lines((T, 1)))["order"]
    assert pend2["total_cents"] == 7125
    assert _patch_event(client, tok, oid, eid, {"tax_rate_bps": 0}).status_code == 200
    assert _patch_tt(client, tok, oid, eid, T["id"], {"fee_cents": 0, "price_cents": 1}).status_code == 200
    r = pay_order(client, b_tok, pend2["id"])
    assert r.status_code == 200, r.text
    _assert_order(r.json()["order"], status="paid", money=(5000, 0, 700, 1425, 7125))
    _assert_ticket(r.json()["tickets"][0], price=5000, fee=700, tax=1425, refunded=None)
    assert ledger_rows(pend2["id"]) == [("payment", 7125)]
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# FT6
# --------------------------------------------------------------------------

def test_refund_excludes_fee(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    _, b_tok = register_user(client)
    ev, (A, C, F) = sale_event(client, tok, oid, [
        {"name": "A", "price_cents": 1000, "fee_cents": 50, "quantity": 20},    # 1000 + 50 + 137
        {"name": "C", "price_cents": 0, "fee_cents": 100, "quantity": 20},      # 0 + 100 + 13
        {"name": "F", "price_cents": 0, "fee_cents": 0, "quantity": 20},
    ], tax_rate_bps=1300)
    eid = ev["id"]

    paid = paid_order(client, b_tok, eid, lines((A, 3)))
    order_id = paid["order"]["id"]
    _assert_order(paid["order"], status="paid", money=(3000, 0, 150, 411, 3561))
    t0, t1, t2 = paid["tickets"]

    # Refund two tickets: each pays back price_paid + tax = 1137; the 50 fee is kept.
    key = "fees-refund-" + random_id()
    r = post_refund(client, tok, oid, order_id, [t0, t1], key=key)
    assert r.status_code == 201, r.text
    body = r.json()
    assert set(body.keys()) == {"refund", "order"}
    assert_refund_shape(body["refund"], order_id=order_id, amount=2 * 1137, ticket_ids=[t0, t1])
    _assert_order(body["order"], status="partially_refunded", money=(3000, 0, 150, 411, 3561))
    g = _order_body(client, b_tok, order_id)
    by_id = {t["id"]: t for t in g["tickets"]}
    for t in (t0, t1):
        _assert_ticket(by_id[t["id"]], price=1000, fee=50, tax=137, refunded=1137, status="void")
    _assert_ticket(by_id[t2["id"]], price=1000, fee=50, tax=137, refunded=None, status="valid")
    assert body["refund"]["amount_cents"] == sum(by_id[t["id"]]["refunded_cents"] for t in (t0, t1))
    assert ledger_rows(order_id) == [("payment", 3561), ("refund", 2274)]

    # A replay returns the original refund and pays nothing more.
    r2 = post_refund(client, tok, oid, order_id, [t1, t0], key=key)
    assert r2.status_code == 201, r2.text
    assert r2.json() == body
    assert ledger_rows(order_id) == [("payment", 3561), ("refund", 2274)]

    # The last ticket: 1137 more, the order is refunded; 150 of fees stay with the org.
    rf = refund_tickets(client, tok, oid, order_id, [t2])
    assert_refund_shape(rf["refund"], amount=1137, ticket_ids=[t2])
    _assert_order(rf["order"], status="refunded", money=(3000, 0, 150, 411, 3561))
    g = _order_body(client, b_tok, order_id)
    assert [t["refunded_cents"] for t in g["tickets"]] == [1137, 1137, 1137]
    assert ledger_rows(order_id) == [("payment", 3561), ("refund", 1137), ("refund", 2274)]

    # Mixed order: fee-only ticket pays back only its tax, a free ticket 0, a priced one price + tax.
    mixed = paid_order(client, b_tok, eid, lines((A, 1), (C, 1), (F, 1)))
    mid = mixed["order"]["id"]
    _assert_order(mixed["order"], status="paid", money=(1000, 0, 150, 150, 1300))
    want = {A["id"]: 1137, C["id"]: 13, F["id"]: 0}
    rf = refund_tickets(client, tok, oid, mid, mixed["tickets"])
    assert_refund_shape(rf["refund"], order_id=mid, amount=1150)
    assert rf["order"]["status"] == "refunded"
    for t in _order_body(client, b_tok, mid)["tickets"]:
        _assert_ticket(t, refunded=want[t["ticket_type_id"]], status="void")
    assert ledger_rows(mid) == [("payment", 1300), ("refund", 1150)]

    # Refunding only a fee-only ticket.
    fo = paid_order(client, b_tok, eid, lines((C, 2)))
    rf = refund_tickets(client, tok, oid, fo["order"]["id"], fo["tickets"][:1])
    assert_refund_shape(rf["refund"], amount=13)
    assert rf["order"]["status"] == "partially_refunded"
    assert ledger_rows(fo["order"]["id"]) == [("payment", 226), ("refund", 13)]
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# FT7
# --------------------------------------------------------------------------

def test_cancel_refunds_fee(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, tok, oid, "staff")
    (_, t1), (_, t2), (_, t3) = register_many(3)
    ev, (A, C, F) = sale_event(client, tok, oid, [
        {"name": "A", "price_cents": 1000, "fee_cents": 50, "quantity": 20},    # 1187 per ticket
        {"name": "C", "price_cents": 0, "fee_cents": 100, "quantity": 20},      # 113 per ticket
        {"name": "F", "price_cents": 0, "fee_cents": 0, "quantity": 20},
    ], tax_rate_bps=1300)
    eid = ev["id"]

    o1 = paid_order(client, t1, eid, lines((A, 2)))                 # 2374, one ticket checked in
    r = check_in(client, s_tok, oid, eid, o1["tickets"][0]["code"])
    assert r.status_code == 200, r.text
    o2 = paid_order(client, t2, eid, lines((A, 2)))                 # 2374, one ticket refunded first
    pre = refund_tickets(client, tok, oid, o2["order"]["id"], o2["tickets"][:1])
    assert pre["refund"]["amount_cents"] == 1137
    o3 = paid_order(client, t3, eid, lines((C, 1)))                 # 113
    o4 = create_order(client, t1, eid, lines((F, 1)))               # free, paid
    assert o4["order"]["status"] == "paid"
    o5 = create_order(client, t2, eid, lines((A, 1)))["order"]      # pending

    _, before = _ledger(client, tok, oid)
    assert before == _summary(gross=4861, refunded=1137, fees=300, tax=561 - 137)

    r = cancel_event(client, tok, oid, eid)
    assert r.status_code == 200, r.text
    _assert_event(r.json()["event"], tax=1300)
    assert r.json()["event"]["status"] == "cancelled"

    # Each ticket voided by the cancellation pays back price_paid + fee + tax.
    g1 = _order_body(client, t1, o1["order"]["id"])
    assert g1["order"]["status"] == "refunded"
    for t in g1["tickets"]:
        _assert_ticket(t, price=1000, fee=50, tax=137, refunded=1187, status="void")
    g2 = _order_body(client, t2, o2["order"]["id"])
    assert g2["order"]["status"] == "refunded"
    assert [t["refunded_cents"] for t in g2["tickets"]] == [1137, 1187]   # earlier refund kept its value
    g3 = _order_body(client, t3, o3["order"]["id"])
    assert g3["order"]["status"] == "refunded"
    _assert_ticket(g3["tickets"][0], price=0, fee=100, tax=13, refunded=113, status="void")
    g4 = _order_body(client, t1, o4["order"]["id"])
    assert g4["order"]["status"] == "refunded"
    _assert_ticket(g4["tickets"][0], price=0, fee=0, tax=0, refunded=0, status="void")
    g5 = _order_body(client, t2, o5["id"])
    assert g5["order"]["status"] == "cancelled" and g5["tickets"] == []
    for g in (g1, g2, g3, g4):
        _assert_order(g["order"])
        _assert_tickets_sum_to_order(g["order"], g["tickets"])

    # One refund entry per order with money to give back, fees included.
    assert ledger_rows(o1["order"]["id"]) == [("payment", 2374), ("refund", 2374)]
    assert ledger_rows(o2["order"]["id"]) == [("payment", 2374), ("refund", 1137), ("refund", 1187)]
    assert ledger_rows(o3["order"]["id"]) == [("payment", 113), ("refund", 113)]
    assert ledger_rows(o4["order"]["id"]) == []
    assert ledger_rows(o5["id"]) == []

    # Only the 50 fee kept by the earlier explicit refund remains with the org.
    entries, after = _ledger(client, tok, oid)
    assert after == _summary(gross=4861, refunded=4811, fees=50, tax=0)
    assert after["refunded_cents"] == sum(t["refunded_cents"] for g in (g1, g2, g3, g4)
                                          for t in g["tickets"] if t["status"] == "void")
    assert after["gross_cents"] == sum(g["order"]["total_cents"] for g in (g1, g2, g3, g4, g5)
                                       if g["order"]["paid_at"] is not None)
    assert sorted(e["amount_cents"] for e in entries if e["type"] == "payment") == [113, 2374, 2374]
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# FT8
# --------------------------------------------------------------------------

def test_ledger_fees_tax(client):
    owner, tok, org = owner_with_org(client)
    oid = org["id"]
    team = create_team(client, tok, oid, "Ledger team")
    _, lead_tok = staff_in_teams(client, tok, oid, (team, "lead"))
    _, b_tok = register_user(client)

    ev1, (A, B, C) = sale_event(client, tok, oid, [
        {"name": "A", "price_cents": 1000, "fee_cents": 50, "quantity": 20},    # 1000 + 50 + 137
        {"name": "B", "price_cents": 2000, "quantity": 20},                     # 2000 + 260
        {"name": "C", "price_cents": 0, "fee_cents": 100, "quantity": 20},      # 0 + 100 + 13
    ], tax_rate_bps=1300, team_id=team["id"])
    ev2, (D,) = sale_event(client, tok, oid, [
        {"name": "D", "price_cents": 500, "fee_cents": 25, "quantity": 20},     # 525, no tax
    ])

    zero = _summary(0, 0, 0, 0)
    assert _ledger(client, tok, oid) == ([], zero)
    assert _ledger(client, lead_tok, oid) == ([], zero)

    o1 = paid_order(client, b_tok, ev1["id"], lines((A, 2), (B, 1)))
    _assert_order(o1["order"], status="paid", money=(4000, 0, 100, 534, 4634))
    o2 = paid_order(client, b_tok, ev2["id"], lines((D, 2)))
    _assert_order(o2["order"], status="paid", money=(1000, 0, 50, 0, 1050))
    create_order(client, b_tok, ev1["id"], lines((A, 1)))                       # pending: no effect
    o4 = paid_order(client, b_tok, ev1["id"], lines((C, 1)))
    _assert_order(o4["order"], status="paid", money=(0, 0, 100, 13, 113))

    # Payment entries are the order totals; summary has fees and tax charged.
    entries, s = _ledger(client, tok, oid)
    assert [(e["type"], e["order_id"], e["amount_cents"]) for e in entries] == [
        ("payment", o1["order"]["id"], 4634), ("payment", o2["order"]["id"], 1050),
        ("payment", o4["order"]["id"], 113)]
    assert s == _summary(gross=5797, refunded=0, fees=250, tax=547)
    assert _ledger(client, lead_tok, oid)[1] == _summary(gross=4747, refunded=0, fees=200, tax=547)

    # Refund one A and the B: tax comes back (137 + 260), fees stay.
    a_tk = next(t for t in o1["tickets"] if t["ticket_type_id"] == A["id"])
    b_tk = next(t for t in o1["tickets"] if t["ticket_type_id"] == B["id"])
    rf1 = refund_tickets(client, tok, oid, o1["order"]["id"], [a_tk, b_tk])
    assert rf1["refund"]["amount_cents"] == 1137 + 2260
    assert _ledger(client, tok, oid)[1] == _summary(gross=5797, refunded=3397, fees=250, tax=150)

    # Refund one D (no tax): 500 back, the 25 fee stays.
    rf2 = refund_tickets(client, tok, oid, o2["order"]["id"], o2["tickets"][:1])
    assert rf2["refund"]["amount_cents"] == 500
    assert _ledger(client, tok, oid)[1] == _summary(gross=5797, refunded=3897, fees=250, tax=150)

    # Cancelling event 2 pays back the remaining D in full, fee included.
    assert cancel_event(client, tok, oid, ev2["id"]).status_code == 200
    want = _summary(gross=5797, refunded=4422, fees=225, tax=150)
    entries, s = _ledger(client, tok, oid)
    assert s == want
    assert [(e["type"], e["order_id"], e["amount_cents"]) for e in entries][3:] == [
        ("refund", o1["order"]["id"], 3397), ("refund", o2["order"]["id"], 500),
        ("refund", o2["order"]["id"], 525)]
    # Same summary on every page size.
    for limit in (1, 2, 5):
        assert _ledger(client, tok, oid, limit=limit) == (entries, want)

    # The lead's summary covers only events they lead (event 1), fees and tax included.
    lead_entries, lead_s = _ledger(client, lead_tok, oid)
    assert {e["event_id"] for e in lead_entries} == {ev1["id"]}
    assert lead_s == _summary(gross=4747, refunded=3397, fees=200, tax=150)

    # The invariant, recomputed from the orders and tickets the API returns.
    order_ids = [o["id"] for p in walk_pages(client, f"/api/orgs/{oid}/orders", headers=auth(tok), limit=100)
                 for o in p["items"]]
    bodies = [_order_body(client, tok, i) for i in order_ids]
    paid_orders = [b["order"] for b in bodies if b["order"]["paid_at"] is not None]
    voids = [t for b in bodies for t in b["tickets"] if t["status"] == "void"]
    for b in bodies:
        _assert_order(b["order"])
        for t in b["tickets"]:
            _assert_ticket(t)
    assert s["gross_cents"] == sum(o["total_cents"] for o in paid_orders)
    assert s["refunded_cents"] == sum(t["refunded_cents"] for t in voids)
    fee_back = sum(t["refunded_cents"] - t["price_paid_cents"] - t["tax_cents"] for t in voids)
    assert s["fees_cents"] == sum(o["fees_cents"] for o in paid_orders) - fee_back
    assert s["tax_cents"] == sum(o["tax_cents"] for o in paid_orders) - sum(t["tax_cents"] for t in voids)
    payments = {e["order_id"]: e["amount_cents"] for e in entries if e["type"] == "payment"}
    assert payments == {o["id"]: o["total_cents"] for o in paid_orders}
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# FT9
# --------------------------------------------------------------------------

def test_promotion_pricing(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    ev, (P, Q, Z) = sale_event(client, tok, oid, [
        {"name": "P", "price_cents": 1000, "fee_cents": 50, "quantity": 1},
        {"name": "Q", "price_cents": 0, "fee_cents": 100, "quantity": 1},
        {"name": "Z", "price_cents": 0, "fee_cents": 0, "quantity": 1},
    ], tax_rate_bps=1300)
    eid = ev["id"]
    (_, a_tok), (_, b_tok), (_, c_tok) = register_many(3)
    w = register_many(5)

    a = create_order(client, a_tok, eid, lines((P, 1)))["order"]
    _assert_order(a, status="pending", money=(1000, 0, 50, 137, 1187))
    b = create_order(client, b_tok, eid, lines((Q, 1)))["order"]
    _assert_order(b, status="pending", money=(0, 0, 100, 13, 113))
    c = create_order(client, c_tok, eid, lines((Z, 1)))
    assert c["order"]["status"] == "paid" and c["order"]["total_cents"] == 0

    assert join(client, w[0][1], eid, P["id"]) == 1
    assert join(client, w[1][1], eid, P["id"]) == 2
    assert join(client, w[2][1], eid, Q["id"]) == 1
    assert join(client, w[3][1], eid, Q["id"]) == 2
    assert join(client, w[4][1], eid, Z["id"]) == 1

    # Promotions use the current price, fee and tax rate.
    assert _patch_tt(client, tok, oid, eid, P["id"], {"price_cents": 2000, "fee_cents": 100}).status_code == 200
    assert _patch_event(client, tok, oid, eid, {"tax_rate_bps": 1000}).status_code == 200

    # 1. P released by cancel: pending promotion priced 2000 + 100 + 210.
    assert cancel_order(client, a_tok, a["id"]).status_code == 200
    p0 = _promoted_order(client, w[0][1])
    _assert_order(p0, status="pending", items=[_item(P, 1, 2000, 100, 210)], money=(2000, 0, 100, 210, 2310))
    assert p0["user_id"] == w[0][0]["id"] and p0["paid_at"] is None
    held = (assert_ts(p0["expires_at"]) - assert_ts(p0["created_at"])).total_seconds()
    assert abs(held - ORDER_HOLD_SECONDS) <= 5, p0
    assert _order_body(client, w[0][1], p0["id"]) == {"order": p0, "tickets": []}
    # The cancelled original keeps its own prices.
    _assert_order(_order_body(client, a_tok, a["id"])["order"], status="cancelled",
                  money=(1000, 0, 50, 137, 1187))
    r = pay_order(client, w[0][1], p0["id"])
    assert r.status_code == 200, r.text
    _assert_order(r.json()["order"], status="paid", money=(2000, 0, 100, 210, 2310))
    (pt,) = r.json()["tickets"]
    _assert_ticket(pt, price=2000, fee=100, tax=210, refunded=None, status="valid")
    assert ledger_rows(p0["id"]) == [("payment", 2310)]
    assert waitlist_position(client, w[1][1], eid, P["id"]) == 1

    # 2. Price 0 with a fee: the promotion is pending (0 + 100 + 10), not free.
    assert cancel_order(client, b_tok, b["id"]).status_code == 200
    p2 = _promoted_order(client, w[2][1])
    _assert_order(p2, status="pending", items=[_item(Q, 1, 0, 100, 10)], money=(0, 0, 100, 10, 110))
    assert p2["paid_at"] is None and p2["expires_at"] is not None
    assert _order_body(client, w[2][1], p2["id"])["tickets"] == []
    assert ledger_rows(p2["id"]) == []
    assert waitlist_position(client, w[3][1], eid, Q["id"]) == 1

    # Its expiry passes the unit on: the next person also gets a pending 110 order.
    backdate_order(p2["id"])
    poll_until(lambda: (lambda os: (len(os) == 1, os))(list_me_orders(client, w[3][1])), timeout=15)
    p3 = _promoted_order(client, w[3][1])
    _assert_order(p3, status="pending", items=[_item(Q, 1, 0, 100, 10)], money=(0, 0, 100, 10, 110))
    assert _order_body(client, w[2][1], p2["id"])["order"]["status"] == "expired"
    assert waitlist_position(client, w[3][1], eid, Q["id"]) is None

    # 3. Price 0, fee 0, tax 10 %: total 0, so the promotion is paid with its ticket, no ledger entry.
    fr = refund_tickets(client, tok, oid, c["order"]["id"], c["tickets"])
    assert fr["refund"]["amount_cents"] == 0
    p4 = _promoted_order(client, w[4][1])
    _assert_order(p4, status="paid", items=[_item(Z, 1, 0, 0, 0)], money=(0, 0, 0, 0, 0))
    assert p4["expires_at"] is None
    assert_ts(p4["paid_at"])
    g = _order_body(client, w[4][1], p4["id"])
    assert g["order"] == p4 and len(g["tickets"]) == 1
    _assert_ticket(g["tickets"][0], price=0, fee=0, tax=0, refunded=None, status="valid")
    assert ledger_rows(p4["id"]) == []
    assert_error(pay_order(client, w[4][1], p4["id"]), 409, "invalid_order_state")
    assert waitlist_position(client, w[4][1], eid, Z["id"]) is None
    assert reconcile_rows() == []
