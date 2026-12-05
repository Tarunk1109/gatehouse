"""Promo codes contract (Addendum B section 1, slice PB2): PC1-PC8.

Shapes follow DECISIONS 94-103:
- promo code: {id, event_id, code, discount_type, discount_value, max_redemptions,
  redemptions, ticket_type_ids, starts_at, ends_at, active, created_at}; `code` upper
  case; `ticket_type_ids` [] for "every ticket type", else in ticket type creation order;
- order gains `promo_code` (upper-case code or null); items keep `unit_price_cents`
  (pre-discount) and carry `unit_discount_cents` (DECISIONS 90).

Note (PC1): owner and staff can both manage promo codes, so for org members the
promo routes have no 403 case; teams only add 404 for events a staff member can't
see (DECISIONS 95). Promo codes can be created on draft events (the spec does not
restrict it; DECISIONS 95 only blocks cancelled events).
Note (PC2): `discount_type` must be exactly `percent` or `amount` (case-sensitive);
`active: null` is 400 (strict types, DECISIONS 5, 96); an amount above 100,000,000
is 400 (DECISIONS 96).
Note (PC4): a non-string `promo_code` is validation_error; any string that is not a
usable code for this event (including "" or one with bad characters) is
invalid_promo_code (DECISIONS 99). invalid_promo_code (400) comes after the other
400s and before every 409 (DECISIONS 99, spec priority).
Note (PC4): "applies to a ticket type" means the order has a line of an eligible
type, even if its discount is 0 (DECISIONS 100).
Note (PC6): promo_code_already_used is checked before promo_code_exhausted, and
sold_out before both (DECISIONS 99).
Note (PC7): an event cancellation releases the redemptions of the pending orders it
cancels; refunds (including the cancellation's) never release (DECISIONS 101).
Note (PC8): with the same key, an unusable code is 400 invalid_promo_code (checked
before idempotency_conflict, DECISIONS 99); `promo_code: null` is the same body as
no `promo_code` (DECISIONS 99, 102).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import (
    FUTURE_EVENT,
    PAST_EVENT,
    assert_error,
    assert_json,
    assert_order_shape,
    assert_promo_shape,
    assert_refund_shape,
    assert_ticket_shape,
    auth,
    backdate_order,
    cancel_event,
    cancel_order,
    create_event,
    create_promo,
    create_team,
    create_ticket_type,
    get_order,
    idem_key,
    join,
    ledger_rows,
    lines,
    list_me_orders,
    list_promos,
    new_code,
    new_member,
    order_item,
    owner_with_org,
    patch_promo,
    pay_order,
    poll_until,
    post_promo,
    post_promo_order,
    promo_by_id,
    promo_url,
    public_remaining,
    random_id,
    reconcile_rows,
    redemptions,
    refund_tickets,
    register_many,
    register_user,
    sale_event,
    staff_in_teams,
)

JSON_CT = {"Content-Type": "application/json"}


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tax_of(base: int, bps: int) -> int:
    """base * bps / 10000 rounded to the nearest cent, halves up (non-negative base)."""
    return (2 * base * bps + 10_000) // 20_000


def pct_off(price: int, value: int) -> int:
    return price * value // 100


def amt_off(price: int, value: int) -> int:
    return min(value, price)


def _strip(promo: dict) -> dict:
    return {k: v for k, v in promo.items() if k not in ("id", "created_at")}


def _expect(bps: int, spec: list) -> tuple[list[dict], tuple]:
    """spec = [(tt, qty, unit_discount)] in ticket type creation order.

    Returns (expected items, (subtotal, discount, fees, tax, total)).
    """
    items, sub, disc, fees, tax = [], 0, 0, 0, 0
    for tt, q, d in spec:
        price, fee = tt["price_cents"], tt["fee_cents"]
        t = tax_of(price - d + fee, bps)
        items.append(order_item(tt, q, price, discount=d, fee=fee, tax=t))
        sub += q * price
        disc += q * d
        fees += q * fee
        tax += q * t
    return items, (sub, disc, fees, tax, sub - disc + fees + tax)


def _money(order) -> tuple:
    return tuple(order[k] for k in ("subtotal_cents", "discount_cents", "fees_cents", "tax_cents",
                                    "total_cents"))


def _created(r, status: str | None = None, code=...) -> dict:
    """Assert a 201 {order, tickets} body; check promo_code when given; return the body."""
    assert r.status_code == 201, f"expected 201, got {r.status_code}: {r.text[:500]}"
    assert_json(r)
    body = r.json()
    assert isinstance(body, dict) and set(body.keys()) == {"order", "tickets"}, body
    assert_order_shape(body["order"], status=status)
    for t in body["tickets"]:
        assert_ticket_shape(t, order_id=body["order"]["id"])
    if code is not ...:
        assert body["order"]["promo_code"] == code, body["order"]
    return body


def _order_body(client, tok, order_id) -> dict:
    r = get_order(client, tok, order_id)
    assert r.status_code == 200, f"GET order: {r.status_code} {r.text}"
    return r.json()


def _status(client, tok, order_id) -> str:
    return _order_body(client, tok, order_id)["order"]["status"]


def _wait_expired(client, tok, order_id) -> None:
    poll_until(lambda: ((s := _status(client, tok, order_id)) == "expired", s), timeout=15)


# --------------------------------------------------------------------------
# PC1
# --------------------------------------------------------------------------

def test_promo_crud(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, tok, oid, "staff")
    _, b_tok = register_user(client)                         # attendee: not a member
    _, x_tok, org_b = owner_with_org(client)                 # another tenant
    ev, (A, B) = sale_event(client, tok, oid, [
        {"name": "A", "price_cents": 1000, "quantity": 50},
        {"name": "B", "price_cents": 2000, "quantity": 50},
    ])
    eid = ev["id"]

    # Owner, minimal body: defaults, code returned in upper case.
    r = post_promo(client, tok, oid, eid, body={"code": "summer-25", "discount_type": "percent",
                                                 "discount_value": 25})
    assert r.status_code == 201, r.text
    assert_json(r)
    assert set(r.json().keys()) == {"promo_code"}
    p1 = assert_promo_shape(r.json()["promo_code"], event_id=eid, code="SUMMER-25")
    assert _strip(p1) == {
        "event_id": eid, "code": "SUMMER-25", "discount_type": "percent", "discount_value": 25,
        "max_redemptions": None, "redemptions": 0, "ticket_type_ids": [], "starts_at": None,
        "ends_at": None, "active": True,
    }

    # Staff, every field: ticket types deduplicated and returned in creation order.
    r = post_promo(client, s_tok, oid, eid, body={
        "code": "Vip-Early-2027", "discount_type": "amount", "discount_value": 500,
        "max_redemptions": 10, "ticket_type_ids": [B["id"], A["id"], B["id"]],
        "starts_at": "2026-01-01T00:00:00Z", "ends_at": "2031-06-30T23:59:59Z", "active": False,
    })
    assert r.status_code == 201, r.text
    p2 = assert_promo_shape(r.json()["promo_code"], event_id=eid)
    assert _strip(p2) == {
        "event_id": eid, "code": "VIP-EARLY-2027", "discount_type": "amount", "discount_value": 500,
        "max_redemptions": 10, "redemptions": 0, "ticket_type_ids": [A["id"], B["id"]],
        "starts_at": "2026-01-01T00:00:00Z", "ends_at": "2031-06-30T23:59:59Z", "active": False,
    }

    # Offsets are converted to UTC, no offset means UTC; explicit nulls and [] are defaults.
    r = post_promo(client, tok, oid, eid, body={
        "code": "ABCD", "discount_type": "percent", "discount_value": 100, "max_redemptions": None,
        "ticket_type_ids": [], "starts_at": "2026-01-01T05:30:00+05:30", "ends_at": "2030-01-01T00:00:00",
        "active": True,
    })
    assert r.status_code == 201, r.text
    p3 = assert_promo_shape(r.json()["promo_code"], event_id=eid, code="ABCD")
    assert (p3["starts_at"], p3["ends_at"]) == ("2026-01-01T00:00:00Z", "2030-01-01T00:00:00Z")
    assert p3["ticket_type_ids"] == [] and p3["max_redemptions"] is None and p3["active"] is True
    assert len({p1["id"], p2["id"], p3["id"]}) == 3

    # Owner and staff list the same objects, flat, oldest first.
    for t in (tok, s_tok):
        assert list_promos(client, t, oid, eid) == [p1, p2, p3]

    # A draft event can have promo codes; they are listed only under that event.
    draft = create_event(client, tok, oid, title="Draft", **FUTURE_EVENT)
    create_ticket_type(client, tok, oid, draft["id"])
    pd = create_promo(client, s_tok, oid, draft["id"], code="DRAFT-ONLY")
    assert list_promos(client, tok, oid, draft["id"]) == [pd]
    assert pd["id"] not in {p["id"] for p in list_promos(client, tok, oid, eid)}

    # PATCH (owner and staff): only the fields sent change; {} is a no-op.
    r = patch_promo(client, tok, oid, eid, p1["id"], {"max_redemptions": 3})
    assert r.status_code == 200, r.text
    assert_json(r)
    assert set(r.json().keys()) == {"promo_code"}
    assert r.json()["promo_code"] == {**p1, "max_redemptions": 3}
    r = patch_promo(client, s_tok, oid, eid, p1["id"], {"ends_at": "2030-12-31T00:00:00Z", "active": False})
    assert r.status_code == 200, r.text
    assert r.json()["promo_code"] == {**p1, "max_redemptions": 3, "ends_at": "2030-12-31T00:00:00Z",
                                      "active": False}
    r = patch_promo(client, s_tok, oid, eid, p1["id"], {"max_redemptions": None, "ends_at": None,
                                                        "active": True})
    assert r.status_code == 200, r.text
    assert r.json()["promo_code"] == p1
    r = patch_promo(client, tok, oid, eid, p2["id"], {})
    assert r.status_code == 200, r.text
    assert r.json()["promo_code"] == p2
    r = patch_promo(client, tok, oid, eid, p2["id"], {"active": True})
    assert r.status_code == 200, r.text
    p2 = {**p2, "active": True}
    assert r.json()["promo_code"] == p2
    assert list_promos(client, s_tok, oid, eid) == [p1, p2, p3]

    # Redemptions show on the list and on PATCH responses; codes match ignoring case.
    o = _created(post_promo_order(client, b_tok, eid, lines((A, 2)), code="sUmMeR-25"), "pending",
                 code="SUMMER-25")
    assert o["order"]["discount_cents"] == 500
    assert redemptions(client, tok, oid, eid, p1["id"]) == 1
    r = patch_promo(client, s_tok, oid, eid, p1["id"], {"max_redemptions": 5})
    assert r.status_code == 200, r.text
    assert r.json()["promo_code"]["redemptions"] == 1
    assert r.json()["promo_code"]["max_redemptions"] == 5

    # 401 without a valid token.
    for headers in ({}, {"Authorization": "Bearer nope"}):
        assert_error(client.get(promo_url(oid, eid), headers=headers), 401, "unauthenticated")
        assert_error(client.post(promo_url(oid, eid), json={"code": "ZZZZ", "discount_type": "percent",
                                                            "discount_value": 5}, headers=headers),
                     401, "unauthenticated")
        assert_error(client.patch(promo_url(oid, eid, p1["id"]), json={"active": False}, headers=headers),
                     401, "unauthenticated")

    # Non-members (an attendee who bought, another org's owner): 404 on all three routes.
    for t in (b_tok, x_tok):
        assert_error(client.get(promo_url(oid, eid), headers=auth(t)), 404, "not_found")
        assert_error(post_promo(client, t, oid, eid), 404, "not_found")
        assert_error(patch_promo(client, t, oid, eid, p1["id"], {"active": False}), 404, "not_found")
    # Another org's path with this event: 404 for that org's owner.
    assert_error(client.get(promo_url(org_b["id"], eid), headers=auth(x_tok)), 404, "not_found")
    assert_error(post_promo(client, x_tok, org_b["id"], eid), 404, "not_found")
    assert_error(patch_promo(client, x_tok, org_b["id"], eid, p1["id"], {"active": False}), 404, "not_found")

    # Unknown or malformed event / promo ids, and a promo of another event: 404.
    for bad in (random_id(), "not-an-id"):
        for t in (tok, s_tok):
            assert_error(client.get(promo_url(oid, bad), headers=auth(t)), 404, "not_found")
            assert_error(post_promo(client, t, oid, bad), 404, "not_found")
            assert_error(patch_promo(client, t, oid, bad, p1["id"], {"active": False}), 404, "not_found")
            assert_error(patch_promo(client, t, oid, eid, bad, {"active": False}), 404, "not_found")
    assert_error(patch_promo(client, tok, oid, eid, pd["id"], {"active": False}), 404, "not_found")
    assert_error(patch_promo(client, tok, oid, draft["id"], p1["id"], {"active": False}), 404, "not_found")

    # Teams: staff in a team can't see another team's event (404) but manage codes on
    # events they cover (no 403 exists for promo routes).
    music = create_team(client, tok, oid, "Music")
    sports = create_team(client, tok, oid, "Sports")
    _, m_tok = staff_in_teams(client, tok, oid, (music, "member"))
    ev_s, _ = sale_event(client, tok, oid, [{"quantity": 5}], title="Sports", team_id=sports["id"])
    ev_m, _ = sale_event(client, tok, oid, [{"quantity": 5}], title="Music", team_id=music["id"])
    ps = create_promo(client, tok, oid, ev_s["id"])
    assert_error(client.get(promo_url(oid, ev_s["id"]), headers=auth(m_tok)), 404, "not_found")
    assert_error(post_promo(client, m_tok, oid, ev_s["id"]), 404, "not_found")
    assert_error(patch_promo(client, m_tok, oid, ev_s["id"], ps["id"], {"active": False}), 404, "not_found")
    assert promo_by_id(client, tok, oid, ev_s["id"], ps["id"]) == ps
    pm = create_promo(client, m_tok, oid, ev_m["id"])
    assert list_promos(client, m_tok, oid, ev_m["id"]) == [pm]
    r = patch_promo(client, m_tok, oid, ev_m["id"], pm["id"], {"active": False})
    assert r.status_code == 200 and r.json()["promo_code"] == {**pm, "active": False}, r.text
    pn = create_promo(client, m_tok, oid, eid)                       # no-team event: covered
    assert list_promos(client, m_tok, oid, eid)[-1] == pn


# --------------------------------------------------------------------------
# PC2
# --------------------------------------------------------------------------

def test_promo_validation(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, tok, oid, "staff")
    ev, (A, B) = sale_event(client, tok, oid, [{"name": "A"}, {"name": "B"}])
    eid = ev["id"]
    ev2, (C,) = sale_event(client, tok, oid, [{"name": "C"}])
    draft = create_event(client, tok, oid, title="Draft")
    D = create_ticket_type(client, tok, oid, draft["id"], name="D")
    _, x_tok, org_x = owner_with_org(client)
    ev_x, (X,) = sale_event(client, x_tok, org_x["id"], [{"name": "X"}])

    def base(**over):
        b = {"code": new_code("V"), "discount_type": "percent", "discount_value": 10}
        b.update(over)
        return b

    def bad(body, t=tok):
        assert_error(post_promo(client, t, oid, eid, body=body), 400, "validation_error")

    # code: required string, 4-32 of letters, digits, hyphen.
    no_code = base()
    del no_code["code"]
    bad(no_code)
    for code in (None, 1234, ["ABCD"], {"c": "ABCD"}, True, "", "ABC", "A" * 33, "AB CD", "ABC_1",
                 "ABC!1", "ABCD.", "ÄBCD", "ABCD\u0000", " ABCD", "ABCD\n", "AB/CD", "ab%cd"):
        bad(base(code=code))
    for code in ("ABCD", "abcd-1234", "0000", "A" * 32, "a-b-c-d", "Z9-z9"):
        p = create_promo(client, tok, oid, eid, code=code, discount_value=5)
        assert p["code"] == code.upper()

    # discount_type: required, exactly percent or amount.
    no_type = base()
    del no_type["discount_type"]
    bad(no_type)
    for dt in (None, "", "fixed", "Percent", "AMOUNT", "percentage", 1, ["percent"]):
        bad(base(discount_type=dt))

    # discount_value: required integer; percent 1-100, amount at least 1 (B has no upper bound;
    # past the bigint storage range is 400, never 500).
    no_value = base()
    del no_value["discount_value"]
    bad(no_value)
    for v in (0, -1, 101, 1000, 1.5, 10.0, "10", True, None, [10]):
        bad(base(discount_type="percent", discount_value=v))
    for v in (0, -5, 2**63, 10**30, 2.5, "500", False, None):
        bad(base(discount_type="amount", discount_value=v))
    for dt, v in (("percent", 1), ("percent", 100), ("amount", 1), ("amount", 100_000_000),
                  ("amount", 100_000_001), ("amount", 2**63 - 1)):
        p = create_promo(client, s_tok, oid, eid, discount_type=dt, discount_value=v)
        assert (p["discount_type"], p["discount_value"]) == (dt, v)

    # max_redemptions: integer >= 1 or null.
    for v in (0, -1, 1.5, "3", True, [1]):
        bad(base(max_redemptions=v))
    assert create_promo(client, tok, oid, eid, max_redemptions=1)["max_redemptions"] == 1
    assert create_promo(client, tok, oid, eid, max_redemptions=None)["max_redemptions"] is None

    # ticket_type_ids: a list of this event's ticket types only.
    for v in ("abc", A["id"], 5, {"id": A["id"]}, [1], [None], ["not-an-id"], [""], [random_id()],
              [C["id"]], [D["id"]], [X["id"]], [A["id"], C["id"]], [B["id"], X["id"]]):
        bad(base(ticket_type_ids=v))
    assert create_promo(client, tok, oid, eid, ticket_type_ids=[A["id"]])["ticket_type_ids"] == [A["id"]]
    assert create_promo(client, tok, oid, eid, ticket_type_ids=[])["ticket_type_ids"] == []
    assert create_promo(client, tok, oid, ev2["id"], ticket_type_ids=[C["id"]])["ticket_type_ids"] == [C["id"]]

    # starts_at / ends_at: timestamps; ends_at after starts_at.
    for field in ("starts_at", "ends_at"):
        for v in ("not-a-date", 123, "2027-13-01T00:00:00Z", "2027-02-30T00:00:00Z", True, ["2027"]):
            bad(base(**{field: v}))
    bad(base(starts_at="2027-01-01T00:00:00Z", ends_at="2027-01-01T00:00:00Z"))
    bad(base(starts_at="2027-01-02T00:00:00Z", ends_at="2027-01-01T00:00:00Z"))
    bad(base(starts_at="2027-01-01T06:00:00+05:00", ends_at="2027-01-01T01:00:00Z"))   # equal in UTC
    p = create_promo(client, tok, oid, eid, ends_at="2020-01-01T00:00:00Z")            # past end is allowed
    assert (p["starts_at"], p["ends_at"]) == (None, "2020-01-01T00:00:00Z")
    p = create_promo(client, tok, oid, eid, starts_at="2099-01-01T00:00:00Z")
    assert (p["starts_at"], p["ends_at"]) == ("2099-01-01T00:00:00Z", None)
    p = create_promo(client, tok, oid, eid, starts_at=None, ends_at=None)
    assert (p["starts_at"], p["ends_at"]) == (None, None)

    # active: boolean.
    for v in ("true", 1, 0, None, "false", [True]):
        bad(base(active=v))
    assert create_promo(client, tok, oid, eid, active=False)["active"] is False

    # Unknown or read-only fields, wrong body types, bad JSON.
    for extra in ({"foo": 1}, {"redemptions": 0}, {"id": random_id()}, {"event_id": eid},
                  {"created_at": "2027-01-01T00:00:00Z"}, {"promo_code": "ABCD"}):
        bad(base(**extra))
    for body in ([], "ABCD", 5):
        bad(body)
    for raw in (b"", b"null", b"{", b'{"code": "ABCD",}', b"\xff\xfe"):
        r = client.post(promo_url(oid, eid), content=raw, headers={**auth(tok), **JSON_CT})
        assert_error(r, 400, "validation_error")

    # Messages never echo the input.
    msg = assert_error(post_promo(client, tok, oid, eid, body=base(code="SECRET<script>XYZ")), 400,
                       "validation_error")
    assert "SECRET" not in msg and "<script>" not in msg

    # None of the failures created anything.
    before = list_promos(client, tok, oid, eid)

    # promo_code_taken: unique within the event, ignoring case.
    taken = create_promo(client, tok, oid, eid, code="Dupe-Code")
    assert taken["code"] == "DUPE-CODE"
    for code in ("DUPE-CODE", "dupe-code", "dUpE-cOdE"):
        r = post_promo(client, s_tok, oid, eid, body=base(code=code, discount_type="amount",
                                                         discount_value=99))
        assert_error(r, 409, "promo_code_taken")
    # 400 still comes before the 409.
    assert_error(post_promo(client, tok, oid, eid, body=base(code="dupe-code", discount_value=0)),
                 400, "validation_error")
    # Same code on another event of the org, and in another org: fine.
    assert create_promo(client, tok, oid, ev2["id"], code="dupe-code")["code"] == "DUPE-CODE"
    assert create_promo(client, tok, oid, draft["id"], code="DUPE-CODE")["code"] == "DUPE-CODE"
    assert create_promo(client, x_tok, org_x["id"], ev_x["id"], code="Dupe-code")["code"] == "DUPE-CODE"
    after = list_promos(client, tok, oid, eid)
    assert after == before + [taken]

    # Cancelled event: 400 first, then event_cancelled (also for a taken code); the list still works.
    assert cancel_event(client, tok, oid, ev2["id"]).status_code == 200
    assert_error(post_promo(client, tok, oid, ev2["id"], body=base(discount_value=500)), 400,
                 "validation_error")
    assert_error(post_promo(client, tok, oid, ev2["id"], body=base()), 409, "event_cancelled")
    assert_error(post_promo(client, s_tok, oid, ev2["id"], body=base(code="DUPE-CODE")), 409,
                 "event_cancelled")
    listed = list_promos(client, tok, oid, ev2["id"])
    assert [p["code"] for p in listed][-1] == "DUPE-CODE"


# --------------------------------------------------------------------------
# PC3
# --------------------------------------------------------------------------

def test_promo_patch(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, tok, oid, "staff")
    users = [u[1] for u in register_many(5)]
    ev, (A, B) = sale_event(client, tok, oid, [{"name": "A", "price_cents": 1000, "quantity": 50},
                                               {"name": "B", "price_cents": 500, "quantity": 50}])
    eid = ev["id"]
    p = create_promo(client, tok, oid, eid, code="patch-me", discount_type="percent", discount_value=10,
                     max_redemptions=5, ticket_type_ids=[A["id"]], starts_at="2026-01-01T00:00:00Z",
                     ends_at="2031-01-01T00:00:00Z")
    pid = p["id"]

    def patch(body, t=tok):
        return patch_promo(client, t, oid, eid, pid, body)

    # Every field other than max_redemptions, ends_at and active is 400, alone or mixed in.
    for body in ({"code": "NEW-CODE"}, {"code": "PATCH-ME"}, {"discount_type": "amount"},
                 {"discount_value": 20}, {"ticket_type_ids": [B["id"]]}, {"ticket_type_ids": []},
                 {"starts_at": "2026-06-01T00:00:00Z"}, {"starts_at": None}, {"redemptions": 0},
                 {"id": pid}, {"event_id": eid}, {"created_at": "2026-01-01T00:00:00Z"}, {"foo": 1},
                 {"active": False, "code": "OTHER-1"}, {"max_redemptions": 9, "discount_value": 50},
                 {"ends_at": None, "starts_at": None}):
        for t in (tok, s_tok):
            assert_error(patch(body, t), 400, "validation_error")
    # Bad values for the allowed fields.
    for body in ({"max_redemptions": 0}, {"max_redemptions": -1}, {"max_redemptions": "3"},
                 {"max_redemptions": 2.5}, {"max_redemptions": True},
                 {"ends_at": "soon"}, {"ends_at": 5}, {"ends_at": "2026-01-01T00:00:00Z"},     # == starts_at
                 {"ends_at": "2025-12-31T23:59:59Z"},                                          # before starts_at
                 {"active": "false"}, {"active": 0}, {"active": None}):
        assert_error(patch(body), 400, "validation_error")
    for body in ([], "x"):
        assert_error(patch(body), 400, "validation_error")
    for raw in (b"", b"null"):
        r = client.patch(promo_url(oid, eid, pid), content=raw, headers={**auth(tok), **JSON_CT})
        assert_error(r, 400, "validation_error")
    r = client.patch(promo_url(oid, eid, pid), content=b"{nope", headers={**auth(tok), **JSON_CT})
    assert_error(r, 400, "validation_error")
    assert promo_by_id(client, tok, oid, eid, pid) == p

    # Allowed changes.
    r = patch({})
    assert r.status_code == 200 and r.json() == {"promo_code": p}, r.text
    r = patch({"ends_at": "2030-01-01T05:00:00+05:00"}, s_tok)
    assert r.status_code == 200, r.text
    assert r.json()["promo_code"] == {**p, "ends_at": "2030-01-01T00:00:00Z"}
    r = patch({"ends_at": None})
    assert r.status_code == 200 and r.json()["promo_code"]["ends_at"] is None, r.text
    r = patch({"max_redemptions": None, "active": False}, s_tok)
    assert r.status_code == 200, r.text
    assert r.json()["promo_code"] == {**p, "ends_at": None, "max_redemptions": None, "active": False}
    r = patch({"max_redemptions": 5, "active": True, "ends_at": "2031-01-01T00:00:00Z"})
    assert r.status_code == 200 and r.json()["promo_code"] == p, r.text
    assert promo_by_id(client, s_tok, oid, eid, pid) == p

    # Three redemptions.
    orders = []
    for t in users[:3]:
        body = _created(post_promo_order(client, t, eid, lines((A, 1), (B, 2)), code="Patch-Me"),
                        "pending", code="PATCH-ME")
        orders.append(body["order"])
    assert redemptions(client, tok, oid, eid, pid) == 3

    # Below the count: 409, nothing changes; equal is allowed.
    for v in (1, 2):
        for t in (tok, s_tok):
            assert_error(patch({"max_redemptions": v}, t), 409, "max_redemptions_below_used")
    assert_error(patch({"max_redemptions": 2, "active": False}), 409, "max_redemptions_below_used")
    assert promo_by_id(client, tok, oid, eid, pid) == {**p, "redemptions": 3}
    # A bad field next to a too-low max is still 400.
    assert_error(patch({"max_redemptions": 2, "code": "NOPE-1"}), 400, "validation_error")
    r = patch({"max_redemptions": 3})
    assert r.status_code == 200, r.text
    assert r.json()["promo_code"] == {**p, "redemptions": 3, "max_redemptions": 3}

    # At the new max the code is exhausted; raising the max makes room again.
    assert_error(post_promo_order(client, users[3], eid, lines((A, 1)), code="PATCH-ME"), 409,
                 "promo_code_exhausted")
    assert patch({"max_redemptions": 4}, s_tok).status_code == 200
    _created(post_promo_order(client, users[3], eid, lines((A, 1)), code="PATCH-ME"), "pending",
             code="PATCH-ME")
    assert redemptions(client, tok, oid, eid, pid) == 4
    assert_error(patch({"max_redemptions": 3}), 409, "max_redemptions_below_used")

    # A cancelled order gives its redemption back, so 3 is allowed again.
    assert cancel_order(client, users[0], orders[0]["id"]).status_code == 200
    assert redemptions(client, tok, oid, eid, pid) == 3
    r = patch({"max_redemptions": 3})
    assert r.status_code == 200 and r.json()["promo_code"]["max_redemptions"] == 3, r.text
    r = patch({"max_redemptions": None})
    assert r.status_code == 200 and r.json()["promo_code"]["max_redemptions"] is None, r.text

    # Cancelled event: 400 first, then event_cancelled; the list still works.
    assert cancel_event(client, tok, oid, eid).status_code == 200
    assert_error(patch({"code": "X-CODE"}), 400, "validation_error")
    assert_error(patch({"max_redemptions": 0}), 400, "validation_error")
    assert_error(patch({"active": False}), 409, "event_cancelled")
    assert_error(patch({}, s_tok), 409, "event_cancelled")
    listed = list_promos(client, tok, oid, eid)
    assert [x["id"] for x in listed] == [pid]
    assert listed[0]["active"] is True and listed[0]["max_redemptions"] is None
    # The event cancellation cancelled the 3 pending orders, releasing their redemptions.
    assert listed[0]["redemptions"] == 0


# --------------------------------------------------------------------------
# PC4
# --------------------------------------------------------------------------

def test_promo_invalid_same_message(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    _, b_tok = register_user(client)
    ev, (A, B, Z, ONE) = sale_event(client, tok, oid, [
        {"name": "A", "price_cents": 1000, "quantity": 50, "max_per_order": 5},
        {"name": "B", "price_cents": 2000, "quantity": 50},
        {"name": "Z", "price_cents": 0, "quantity": 50},
        {"name": "One", "price_cents": 1000, "quantity": 1},
    ])
    eid = ev["id"]
    now = _now()
    ok = create_promo(client, tok, oid, eid, code="WORKS-OK")
    inactive = create_promo(client, tok, oid, eid, code="NOT-ACTIVE", active=False)
    later = create_promo(client, tok, oid, eid, code="NOT-YET", starts_at=_iso(now + timedelta(days=2)))
    ended = create_promo(client, tok, oid, eid, code="ALL-OVER", ends_at=_iso(now - timedelta(days=2)))
    ended2 = create_promo(client, tok, oid, eid, code="WAS-WINDOW", starts_at=_iso(now - timedelta(days=9)),
                          ends_at=_iso(now - timedelta(days=1)))
    only_b = create_promo(client, tok, oid, eid, code="ONLY-B", ticket_type_ids=[B["id"]])
    only_z = create_promo(client, tok, oid, eid, code="ONLY-Z", ticket_type_ids=[Z["id"]])
    window = create_promo(client, tok, oid, eid, code="IN-WINDOW", starts_at=_iso(now - timedelta(days=1)),
                          ends_at=_iso(now + timedelta(days=1)))
    ev2, (C,) = sale_event(client, tok, oid, [{"name": "C"}])
    create_promo(client, tok, oid, ev2["id"], code="OTHER-EVENT")
    _, x_tok, org_x = owner_with_org(client)
    ev_x, _ = sale_event(client, x_tok, org_x["id"])
    create_promo(client, x_tok, org_x["id"], ev_x["id"], code="OTHER-ORG")
    # The one ticket of "One" is sold, so it is sold out.
    _created(post_promo_order(client, register_user(client)[1], eid, lines((ONE, 1))), "pending")
    remaining = public_remaining(client, eid)
    promos_before = list_promos(client, tok, oid, eid)

    cases = {
        "unknown": ("NO-SUCH-CODE", lines((A, 1))),
        "unknown lower": ("no-such-code", lines((A, 1))),
        "inactive": ("not-active", lines((A, 1))),
        "before starts_at": ("NOT-YET", lines((A, 1))),
        "after ends_at": ("All-Over", lines((A, 1))),
        "after window": ("WAS-WINDOW", lines((A, 1))),
        "ineligible": ("only-b", lines((A, 2))),
        "ineligible multi": ("ONLY-Z", lines((A, 1), (B, 1))),
        "other event": ("OTHER-EVENT", lines((A, 1))),
        "other org": ("OTHER-ORG", lines((A, 1))),
        "empty": ("", lines((A, 1))),
        "bad chars": ("NO SUCH!", lines((A, 1))),
        "too short": ("ab", lines((A, 1))),
        "too long": ("A" * 40, lines((A, 1))),
        "sold out line": ("NO-SUCH-CODE", lines((ONE, 1))),               # 400 before sold_out 409
    }
    messages = {}
    for name, (code, items) in cases.items():
        r = post_promo_order(client, b_tok, eid, items, code=code)
        messages[name] = assert_error(r, 400, "invalid_promo_code")
    assert len(set(messages.values())) == 1, messages
    msg = next(iter(messages.values()))
    for word in ("NO-SUCH", "NOT-ACTIVE", "ONLY-B", "OTHER-EVENT", "OTHER-ORG"):
        assert word.lower() not in msg.lower(), msg

    # Started event: invalid_promo_code (400) comes before sales_closed (409).
    past, (P,) = sale_event(client, tok, oid, [{"name": "P"}], **PAST_EVENT)
    create_promo(client, tok, oid, past["id"], code="PAST-CODE")
    assert assert_error(post_promo_order(client, b_tok, past["id"], lines((P, 1)), code="NOPE-NOPE"),
                        400, "invalid_promo_code") == msg
    assert_error(post_promo_order(client, b_tok, past["id"], lines((P, 1)), code="PAST-CODE"), 409,
                 "sales_closed")
    # Other 400s come first.
    assert_error(post_promo_order(client, b_tok, eid, lines((A, 6)), code="NOPE-NOPE"), 400,
                 "max_per_order_exceeded")
    assert_error(post_promo_order(client, b_tok, eid, lines((C, 1)), code="NOPE-NOPE"), 400,
                 "validation_error")
    # A non-string promo_code is a validation error, not invalid_promo_code.
    for v in (123, ["WORKS-OK"], {"code": "WORKS-OK"}, True, 1.5):
        assert_error(post_promo_order(client, b_tok, eid, lines((A, 1)), code=v), 400, "validation_error")

    # Nothing was held, redeemed or created.
    assert public_remaining(client, eid) == remaining
    assert list_promos(client, tok, oid, eid) == promos_before
    assert all(p["redemptions"] == 0 for p in promos_before)
    assert list_me_orders(client, b_tok) == []

    # A failed request doesn't use up its key: the same key with a usable code works.
    key = idem_key()
    assert_error(post_promo_order(client, b_tok, eid, lines((A, 1)), code="NOT-ACTIVE", key=key), 400,
                 "invalid_promo_code")
    _created(post_promo_order(client, b_tok, eid, lines((A, 1)), code="works-ok", key=key), "pending",
             code="WORKS-OK")

    # Positive controls (each user may redeem a code once).
    users = [u[1] for u in register_many(4)]
    # Eligible line next to an ineligible one: only B is discounted (10% of 2000).
    body = _created(post_promo_order(client, users[0], eid, lines((A, 1), (B, 1)), code="only-b"),
                    "pending", code="ONLY-B")
    assert body["order"]["discount_cents"] == 200
    # A price-0 eligible type: the code applies even though the discount is 0; free order.
    body = _created(post_promo_order(client, users[0], eid, lines((Z, 1)), code="ONLY-Z"), "paid",
                    code="ONLY-Z")
    assert body["order"]["discount_cents"] == 0 and len(body["tickets"]) == 1
    _created(post_promo_order(client, users[0], eid, lines((A, 1)), code="In-Window"), "pending",
             code="IN-WINDOW")
    # promo_code null means no code.
    body = _created(post_promo_order(client, users[1], eid, lines((A, 1)), code=None), "pending", code=None)
    assert body["order"]["discount_cents"] == 0

    # Activating the inactive code, or opening the ended one, makes them work.
    r = patch_promo(client, tok, oid, eid, inactive["id"], {"active": True})
    assert r.status_code == 200, r.text
    _created(post_promo_order(client, users[1], eid, lines((A, 1)), code="NOT-ACTIVE"), "pending",
             code="NOT-ACTIVE")
    r = patch_promo(client, tok, oid, eid, ended["id"], {"ends_at": _iso(now + timedelta(days=3))})
    assert r.status_code == 200, r.text
    _created(post_promo_order(client, users[1], eid, lines((A, 1)), code="ALL-OVER"), "pending",
             code="ALL-OVER")
    # Ending or deactivating a working code makes it invalid, with the same message.
    r = patch_promo(client, tok, oid, eid, ok["id"], {"ends_at": _iso(now - timedelta(hours=1))})
    assert r.status_code == 200, r.text
    assert assert_error(post_promo_order(client, users[2], eid, lines((A, 1)), code="WORKS-OK"), 400,
                        "invalid_promo_code") == msg
    r = patch_promo(client, tok, oid, eid, window["id"], {"active": False})
    assert r.status_code == 200, r.text
    assert assert_error(post_promo_order(client, users[2], eid, lines((A, 1)), code="IN-WINDOW"), 400,
                        "invalid_promo_code") == msg
    assert redemptions(client, tok, oid, eid, later["id"]) == 0
    assert redemptions(client, tok, oid, eid, ended2["id"]) == 0
    assert redemptions(client, tok, oid, eid, only_b["id"]) == 1
    assert redemptions(client, tok, oid, eid, only_z["id"]) == 1


# --------------------------------------------------------------------------
# PC5
# --------------------------------------------------------------------------

def test_promo_discount_math(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    users = [u[1] for u in register_many(8)]
    bps = 1300
    ev, (A, B, C, D) = sale_event(client, tok, oid, [
        {"name": "A", "price_cents": 1999, "fee_cents": 100, "quantity": 100},
        {"name": "B", "price_cents": 1000, "fee_cents": 50, "quantity": 100},
        {"name": "C", "price_cents": 300, "quantity": 100},
        {"name": "D", "price_cents": 1, "quantity": 100},
    ], tax_rate_bps=bps)
    eid = ev["id"]
    create_promo(client, tok, oid, eid, code="PCT15", discount_type="percent", discount_value=15,
                 ticket_type_ids=[A["id"], D["id"]])
    create_promo(client, tok, oid, eid, code="AMT500", discount_type="amount", discount_value=500)
    create_promo(client, tok, oid, eid, code="PCT100", discount_type="percent", discount_value=100)
    big = create_promo(client, tok, oid, eid, code="AMT-BIG", discount_type="amount",
                       discount_value=100_000_000, ticket_type_ids=[C["id"]])

    # Percent floors, only eligible types are discounted, tax on the discounted price, fees untouched.
    # A: floor(1999 * 15 / 100) = 299; D: floor(0.15) = 0; B not eligible.
    assert pct_off(1999, 15) == 299 and pct_off(1, 15) == 0
    items, money = _expect(bps, [(A, 2, 299), (B, 1, 0), (D, 1, 0)])
    assert money == (4999, 598, 250, 605, 5256)     # tax 2 * 234 + 137 + 0
    r = post_promo_order(client, users[0], eid, lines((D, 1), (B, 1), (A, 1), (A, 1)), code="pct15")
    o = _created(r, "pending", code="PCT15")["order"]
    assert o["items"] == items and _money(o) == money
    assert o["subtotal_cents"] == 2 * 1999 + 1000 + 1      # before discount
    pay = pay_order(client, users[0], o["id"])
    assert pay.status_code == 200, pay.text
    paid = pay.json()
    assert_order_shape(paid["order"], status="paid")
    assert paid["order"]["items"] == items and _money(paid["order"]) == money
    assert paid["order"]["promo_code"] == "PCT15"
    by_tt = {A["id"]: (1700, 100, 234), B["id"]: (1000, 50, 137), D["id"]: (1, 0, 0)}
    assert len(paid["tickets"]) == 4
    for t in paid["tickets"]:
        assert_ticket_shape(t, order_id=o["id"])
        assert (t["price_paid_cents"], t["fee_cents"], t["tax_cents"]) == by_tt[t["ticket_type_id"]], t
        assert t["price_cents"] == t["price_paid_cents"]
    assert sum(t["price_paid_cents"] + t["fee_cents"] + t["tax_cents"] for t in paid["tickets"]) == money[4]
    assert ledger_rows(o["id"]) == [("payment", money[4])]
    assert _order_body(client, users[0], o["id"]) == paid
    # A refund of a discounted ticket returns price_paid + tax.
    a_ticket = next(t for t in paid["tickets"] if t["ticket_type_id"] == A["id"])
    rf = refund_tickets(client, tok, oid, o["id"], [a_ticket])
    assert_refund_shape(rf["refund"], order_id=o["id"], amount=1700 + 234)
    assert rf["order"]["promo_code"] == "PCT15"

    # Amount: min(value, price) per ticket; C (300) is capped at its price.
    items, money = _expect(bps, [(A, 1, 500), (B, 1, 500), (C, 2, 300)])
    assert money == (3599, 1600, 150, 280, 2429)    # tax 208 + 72 + 0
    o = _created(post_promo_order(client, users[1], eid, lines((A, 1), (B, 1), (C, 2)), code="AMT500"),
                 "pending", code="AMT500")["order"]
    assert o["items"] == items and _money(o) == money

    # 100 %: every price is 0 but fees (and their tax) remain, so the order is not free.
    items, money = _expect(bps, [(A, 1, 1999), (C, 1, 300)])
    assert money == (2299, 2299, 100, 13, 113)
    body = _created(post_promo_order(client, users[2], eid, lines((A, 1), (C, 1)), code="pct100"),
                    "pending", code="PCT100")
    assert body["order"]["items"] == items and _money(body["order"]) == money and body["tickets"] == []
    paid = pay_order(client, users[2], body["order"]["id"]).json()
    assert sorted((t["price_paid_cents"], t["fee_cents"], t["tax_cents"]) for t in paid["tickets"]) == \
        [(0, 0, 0), (0, 100, 13)]
    assert ledger_rows(body["order"]["id"]) == [("payment", 113)]

    # A full discount with no fee: total 0, so the order is paid at once, tickets issued, no ledger.
    items, money = _expect(bps, [(C, 3, 300)])
    assert money == (900, 900, 0, 0, 0)
    body = _created(post_promo_order(client, users[3], eid, lines((C, 3)), code="amt-big"), "paid",
                    code="AMT-BIG")
    fo = body["order"]
    assert fo["items"] == items and _money(fo) == money
    assert fo["expires_at"] is None and fo["card_last4"] is None and fo["paid_at"] is not None
    assert len(body["tickets"]) == 3
    for t in body["tickets"]:
        assert (t["price_paid_cents"], t["fee_cents"], t["tax_cents"], t["status"]) == (0, 0, 0, "valid")
    assert ledger_rows(fo["id"]) == []
    assert redemptions(client, tok, oid, eid, big["id"]) == 1
    assert_error(pay_order(client, users[3], fo["id"]), 409, "invalid_order_state")

    # Without a code nothing is discounted.
    items, money = _expect(bps, [(A, 1, 0), (C, 1, 0)])
    o = _created(post_promo_order(client, users[4], eid, lines((A, 1), (C, 1))), "pending", code=None)["order"]
    assert o["items"] == items and _money(o) == money and o["discount_cents"] == 0

    # No tax: more floors, amount equal to the price, and a large price.
    ev0, (G, H, F, M) = sale_event(client, tok, oid, [
        {"name": "G", "price_cents": 999, "quantity": 10},
        {"name": "H", "price_cents": 1, "quantity": 10},
        {"name": "F", "price_cents": 1000, "quantity": 10},
        {"name": "M", "price_cents": 100_000_000, "quantity": 10},
    ])
    e0 = ev0["id"]
    create_promo(client, tok, oid, e0, code="PCT-33", discount_type="percent", discount_value=33,
                 ticket_type_ids=[G["id"], H["id"], M["id"]])
    create_promo(client, tok, oid, e0, code="PCT-99", discount_type="percent", discount_value=99)
    create_promo(client, tok, oid, e0, code="EXACT", discount_type="amount", discount_value=1000,
                 ticket_type_ids=[F["id"]])
    # 999 * 33 % = 329.67 -> 329; 1 * 33 % -> 0; 100,000,000 * 33 % = 33,000,000.
    items, money = _expect(0, [(G, 2, 329), (H, 1, 0), (M, 1, 33_000_000)])
    o = _created(post_promo_order(client, users[5], e0, lines((G, 2), (H, 1), (M, 1)), code="pct-33"),
                 "pending", code="PCT-33")["order"]
    assert o["items"] == items and _money(o) == money
    assert money[4] == 2 * 670 + 1 + 67_000_000
    # 99 %: 999 -> 989 off (989.01 floored), 1 -> 0 off, 1000 -> 990 off.
    items, money = _expect(0, [(G, 1, 989), (H, 1, 0), (F, 1, 990)])
    o = _created(post_promo_order(client, users[6], e0, lines((G, 1), (H, 1), (F, 1)), code="PCT-99"),
                 "pending", code="PCT-99")["order"]
    assert o["items"] == items and _money(o) == money and money[4] == 10 + 1 + 10
    # Amount exactly the price, no fee, no tax: free.
    body = _created(post_promo_order(client, users[7], e0, lines((F, 2)), code="exact"), "paid",
                    code="EXACT")
    assert _money(body["order"]) == (2000, 2000, 0, 0, 0) and len(body["tickets"]) == 2

    # Prices are fixed at creation: deactivating the code later doesn't change a pending order.
    ev1, (K,) = sale_event(client, tok, oid, [{"name": "K", "price_cents": 2000, "fee_cents": 10,
                                               "quantity": 10}], tax_rate_bps=500)
    pk = create_promo(client, tok, oid, ev1["id"], code="FIXED-AT-CREATE", discount_type="amount",
                      discount_value=750)
    items, money = _expect(500, [(K, 1, 750)])
    o = _created(post_promo_order(client, users[0], ev1["id"], lines((K, 1)), code="FIXED-AT-CREATE"),
                 "pending", code="FIXED-AT-CREATE")["order"]
    assert patch_promo(client, tok, oid, ev1["id"], pk["id"], {"active": False}).status_code == 200
    r = pay_order(client, users[0], o["id"])
    assert r.status_code == 200, r.text
    assert r.json()["order"]["items"] == items and _money(r.json()["order"]) == money
    assert ledger_rows(o["id"]) == [("payment", money[4])]
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# PC6
# --------------------------------------------------------------------------

def test_promo_limits(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    u1, u2, u3, u4 = [u[1] for u in register_many(4)]
    ev, (A, Z, ONE) = sale_event(client, tok, oid, [
        {"name": "A", "price_cents": 1000, "quantity": 100},
        {"name": "Z", "price_cents": 500, "quantity": 100},
        {"name": "One", "price_cents": 1000, "quantity": 1},
    ])
    eid = ev["id"]
    two = create_promo(client, tok, oid, eid, code="ONLY-TWO", max_redemptions=2)
    free = create_promo(client, tok, oid, eid, code="UNLIMITED", discount_type="percent", discount_value=5)
    full = create_promo(client, tok, oid, eid, code="ALL-FREE", discount_type="percent", discount_value=100,
                        ticket_type_ids=[Z["id"]])

    # One redemption per order, however many tickets.
    o1 = _created(post_promo_order(client, u1, eid, lines((A, 5)), code="only-two"), "pending",
                  code="ONLY-TWO")["order"]
    assert redemptions(client, tok, oid, eid, two["id"]) == 1
    o2 = _created(post_promo_order(client, u2, eid, lines((A, 1)), code="ONLY-TWO"), "pending",
                  code="ONLY-TWO")["order"]
    assert redemptions(client, tok, oid, eid, two["id"]) == 2

    # Exhausted: 409, nothing held.
    remaining = public_remaining(client, eid)
    assert_error(post_promo_order(client, u3, eid, lines((A, 1)), code="ONLY-TWO"), 409, "promo_code_exhausted")
    assert_error(post_promo_order(client, u3, eid, lines((A, 2)), code="only-two"), 409, "promo_code_exhausted")
    assert public_remaining(client, eid) == remaining
    assert redemptions(client, tok, oid, eid, two["id"]) == 2
    assert list_me_orders(client, u3) == []
    # u3 can still buy without the code.
    _created(post_promo_order(client, u3, eid, lines((A, 1))), "pending", code=None)

    # Already used while pending (checked before exhausted), any case, any lines.
    for code, items in (("ONLY-TWO", lines((A, 1))), ("only-two", lines((Z, 3)))):
        assert_error(post_promo_order(client, u1, eid, items, code=code), 409, "promo_code_already_used")
    # sold_out comes before both promo 409s.
    _created(post_promo_order(client, u4, eid, lines((ONE, 1))), "pending")
    assert_error(post_promo_order(client, u1, eid, lines((ONE, 1)), code="ONLY-TWO"), 409, "sold_out")
    assert_error(post_promo_order(client, u3, eid, lines((ONE, 1)), code="ONLY-TWO"), 409, "sold_out")

    # Already used after paying, too.
    assert pay_order(client, u1, o1["id"]).status_code == 200
    assert_error(post_promo_order(client, u1, eid, lines((A, 1)), code="ONLY-TWO"), 409,
                 "promo_code_already_used")
    assert redemptions(client, tok, oid, eid, two["id"]) == 2

    # Unlimited code: still once per user.
    _created(post_promo_order(client, u1, eid, lines((A, 1)), code="UNLIMITED"), "pending", code="UNLIMITED")
    assert_error(post_promo_order(client, u1, eid, lines((A, 1)), code="unlimited"), 409,
                 "promo_code_already_used")
    for u in (u2, u3, u4):
        _created(post_promo_order(client, u, eid, lines((A, 1)), code="UNLIMITED"), "pending",
                 code="UNLIMITED")
    assert redemptions(client, tok, oid, eid, free["id"]) == 4
    assert promo_by_id(client, tok, oid, eid, free["id"])["max_redemptions"] is None

    # A free order (paid at once) counts and blocks a second use.
    body = _created(post_promo_order(client, u2, eid, lines((Z, 2)), code="ALL-FREE"), "paid", code="ALL-FREE")
    assert body["order"]["total_cents"] == 0
    assert redemptions(client, tok, oid, eid, full["id"]) == 1
    assert_error(post_promo_order(client, u2, eid, lines((Z, 1)), code="ALL-FREE"), 409,
                 "promo_code_already_used")

    # The same code text on another event is another code.
    ev2, (B,) = sale_event(client, tok, oid, [{"name": "B", "price_cents": 1000}])
    create_promo(client, tok, oid, ev2["id"], code="ONLY-TWO", max_redemptions=1)
    _created(post_promo_order(client, u1, ev2["id"], lines((B, 1)), code="ONLY-TWO"), "pending",
             code="ONLY-TWO")
    assert_error(post_promo_order(client, u2, ev2["id"], lines((B, 1)), code="ONLY-TWO"), 409,
                 "promo_code_exhausted")
    assert redemptions(client, tok, oid, eid, two["id"]) == 2

    # Order and pay results are visible on the orders.
    assert _order_body(client, u2, o2["id"])["order"]["promo_code"] == "ONLY-TWO"
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# PC7
# --------------------------------------------------------------------------

def test_promo_release(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    u1, u2, u3, u4, u5 = [u[1] for u in register_many(5)]
    ev, (A,) = sale_event(client, tok, oid, [{"name": "A", "price_cents": 1000, "quantity": 100}])
    eid = ev["id"]
    p = create_promo(client, tok, oid, eid, code="COMEBACK", max_redemptions=2)
    pid = p["id"]

    def count():
        return redemptions(client, tok, oid, eid, pid)

    def order(u, code="COMEBACK"):
        return _created(post_promo_order(client, u, eid, lines((A, 2)), code=code), code="COMEBACK")["order"]

    # Cancel releases: the count goes down and the same user may use the code again.
    o1 = order(u1)
    assert count() == 1
    r = cancel_order(client, u1, o1["id"])
    assert r.status_code == 200 and r.json()["order"]["status"] == "cancelled", r.text
    assert r.json()["order"]["promo_code"] == "COMEBACK"
    assert count() == 0
    o2 = order(u1, "comeback")
    assert count() == 1

    # Expiry releases (sweeper).
    backdate_order(o2["id"])
    _wait_expired(client, u1, o2["id"])
    poll_until(lambda: ((c := count()) == 0, c), timeout=10)
    o3 = order(u1)
    assert count() == 1

    # Expiry discovered by a late pay releases too.
    backdate_order(o3["id"])
    assert_error(pay_order(client, u1, o3["id"]), 409, "invalid_order_state")
    assert _status(client, u1, o3["id"]) == "expired"
    assert count() == 0
    o4 = order(u1)
    assert count() == 1

    # Paid, then fully refunded: the redemption is kept and the user can't reuse the code.
    paid = pay_order(client, u1, o4["id"]).json()
    rf = refund_tickets(client, tok, oid, o4["id"], paid["tickets"][:1])
    assert rf["order"]["status"] == "partially_refunded"
    assert count() == 1
    rf = refund_tickets(client, tok, oid, o4["id"], paid["tickets"][1:])
    assert rf["order"]["status"] == "refunded"
    assert count() == 1
    assert_error(post_promo_order(client, u1, eid, lines((A, 1)), code="COMEBACK"), 409,
                 "promo_code_already_used")

    # The refund didn't free a slot: one more user fits, then it is exhausted.
    order(u2)
    assert count() == 2
    assert_error(post_promo_order(client, u3, eid, lines((A, 1)), code="COMEBACK"), 409,
                 "promo_code_exhausted")
    # Cancelling u2's pending order frees the slot for u3.
    o_u2 = [o for o in list_me_orders(client, u2) if o["promo_code"] == "COMEBACK"][0]
    assert cancel_order(client, u2, o_u2["id"]).status_code == 200
    order(u3)
    assert count() == 2

    # A free order refunded keeps its redemption too.
    ev_f, (F,) = sale_event(client, tok, oid, [{"name": "F", "price_cents": 800, "quantity": 10}])
    pf = create_promo(client, tok, oid, ev_f["id"], code="FREE-ONCE", discount_type="percent",
                      discount_value=100, max_redemptions=1)
    body = _created(post_promo_order(client, u1, ev_f["id"], lines((F, 1)), code="FREE-ONCE"), "paid",
                    code="FREE-ONCE")
    refund_tickets(client, tok, oid, body["order"]["id"], body["tickets"])
    assert redemptions(client, tok, oid, ev_f["id"], pf["id"]) == 1
    assert_error(post_promo_order(client, u1, ev_f["id"], lines((F, 1)), code="FREE-ONCE"), 409,
                 "promo_code_already_used")
    assert_error(post_promo_order(client, u2, ev_f["id"], lines((F, 1)), code="FREE-ONCE"), 409,
                 "promo_code_exhausted")

    # Event cancellation: the pending order's redemption is released, the paid one's is not.
    ev_c, (T,) = sale_event(client, tok, oid, [{"name": "T", "price_cents": 1000, "quantity": 10}])
    pc = create_promo(client, tok, oid, ev_c["id"], code="CANCEL-ME", max_redemptions=5)
    pend = _created(post_promo_order(client, u1, ev_c["id"], lines((T, 1)), code="CANCEL-ME"), "pending")
    pd = _created(post_promo_order(client, u2, ev_c["id"], lines((T, 1)), code="CANCEL-ME"), "pending")
    assert pay_order(client, u2, pd["order"]["id"]).status_code == 200
    assert redemptions(client, tok, oid, ev_c["id"], pc["id"]) == 2
    assert cancel_event(client, tok, oid, ev_c["id"]).status_code == 200
    assert _status(client, u1, pend["order"]["id"]) == "cancelled"
    assert _status(client, u2, pd["order"]["id"]) == "refunded"
    assert redemptions(client, tok, oid, ev_c["id"], pc["id"]) == 1

    # Waitlist promotions never use a promo code, even when the released order had one.
    ev_w, (W,) = sale_event(client, tok, oid, [{"name": "W", "price_cents": 1000, "fee_cents": 20,
                                                "quantity": 1}])
    pw = create_promo(client, tok, oid, ev_w["id"], code="WAIT-HALF", discount_type="percent",
                      discount_value=50, max_redemptions=1)
    held = _created(post_promo_order(client, u4, ev_w["id"], lines((W, 1)), code="WAIT-HALF"), "pending",
                    code="WAIT-HALF")["order"]
    assert held["discount_cents"] == 500
    assert join(client, u5, ev_w["id"], W["id"]) == 1
    assert cancel_order(client, u4, held["id"]).status_code == 200
    assert redemptions(client, tok, oid, ev_w["id"], pw["id"]) == 0
    (promoted,) = list_me_orders(client, u5)
    assert_order_shape(promoted, status="pending", event_id=ev_w["id"])
    assert promoted["promo_code"] is None
    assert promoted["items"] == [order_item(W, 1, 1000, discount=0, fee=20, tax=0)]
    assert _money(promoted) == (1000, 0, 20, 0, 1020)
    # Refunding a promoted, paid order doesn't touch any redemption either.
    paid_w = pay_order(client, u5, promoted["id"]).json()
    refund_tickets(client, tok, oid, promoted["id"], paid_w["tickets"])
    assert redemptions(client, tok, oid, ev_w["id"], pw["id"]) == 0
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# PC8
# --------------------------------------------------------------------------

def test_promo_idempotency(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    u1, u2, u3 = [u[1] for u in register_many(3)]
    ev, (A, B) = sale_event(client, tok, oid, [{"name": "A", "price_cents": 1000, "quantity": 100},
                                               {"name": "B", "price_cents": 400, "quantity": 100}])
    eid = ev["id"]
    p = create_promo(client, tok, oid, eid, code="IDEM-CODE", discount_type="amount", discount_value=100)
    other = create_promo(client, tok, oid, eid, code="OTHER-CODE")
    one = create_promo(client, tok, oid, eid, code="JUST-ONE", max_redemptions=1)

    # Same key and same body (code case, line order and splitting ignored): one order, one redemption.
    key = idem_key()
    first = post_promo_order(client, u1, eid, lines((A, 2), (B, 1)), code="idem-code", key=key)
    created = _created(first, "pending", code="IDEM-CODE")
    assert created["order"]["discount_cents"] == 300
    for code, items in (("idem-code", lines((A, 2), (B, 1))), ("IDEM-CODE", lines((A, 2), (B, 1))),
                        ("Idem-Code", lines((B, 1), (A, 1), (A, 1)))):
        r = post_promo_order(client, u1, eid, items, code=code, key=key)
        assert r.status_code == 201, r.text
        assert r.json() == created
    assert redemptions(client, tok, oid, eid, p["id"]) == 1
    assert [o["id"] for o in list_me_orders(client, u1)] == [created["order"]["id"]]

    # Same key with a different code, without a code, or with null: idempotency_conflict.
    assert_error(post_promo_order(client, u1, eid, lines((A, 2), (B, 1)), code="OTHER-CODE", key=key), 409,
                 "idempotency_conflict")
    assert_error(post_promo_order(client, u1, eid, lines((A, 2), (B, 1)), key=key), 409,
                 "idempotency_conflict")
    assert_error(post_promo_order(client, u1, eid, lines((A, 2), (B, 1)), code=None, key=key), 409,
                 "idempotency_conflict")
    # Same code, different lines: conflict as before.
    assert_error(post_promo_order(client, u1, eid, lines((A, 1)), code="IDEM-CODE", key=key), 409,
                 "idempotency_conflict")
    # An unusable code is rejected before the key is compared.
    assert_error(post_promo_order(client, u1, eid, lines((A, 2), (B, 1)), code="NO-SUCH", key=key), 400,
                 "invalid_promo_code")
    assert redemptions(client, tok, oid, eid, p["id"]) == 1
    assert redemptions(client, tok, oid, eid, other["id"]) == 0
    assert len(list_me_orders(client, u1)) == 1

    # A new key with the same code is a second use: already used.
    assert_error(post_promo_order(client, u1, eid, lines((A, 2), (B, 1)), code="IDEM-CODE"), 409,
                 "promo_code_already_used")

    # A key first used without a code: adding one conflicts; null is the same as no code.
    key2 = idem_key()
    plain = _created(post_promo_order(client, u2, eid, lines((A, 1)), key=key2), "pending", code=None)
    assert_error(post_promo_order(client, u2, eid, lines((A, 1)), code="IDEM-CODE", key=key2), 409,
                 "idempotency_conflict")
    r = post_promo_order(client, u2, eid, lines((A, 1)), code=None, key=key2)
    assert r.status_code == 201 and r.json() == plain, r.text
    r = post_promo_order(client, u2, eid, lines((A, 1)), key=key2)
    assert r.status_code == 201 and r.json() == plain, r.text
    assert redemptions(client, tok, oid, eid, p["id"]) == 1
    # u2 can still use the code with a fresh key.
    _created(post_promo_order(client, u2, eid, lines((A, 1)), code="IDEM-CODE"), "pending", code="IDEM-CODE")
    assert redemptions(client, tok, oid, eid, p["id"]) == 2

    # A replay after the order was cancelled returns the stored response and redeems nothing.
    assert cancel_order(client, u1, created["order"]["id"]).status_code == 200
    assert redemptions(client, tok, oid, eid, p["id"]) == 1
    r = post_promo_order(client, u1, eid, lines((A, 2), (B, 1)), code="IDEM-CODE", key=key)
    assert r.status_code == 201 and r.json() == created, r.text
    assert redemptions(client, tok, oid, eid, p["id"]) == 1
    assert _status(client, u1, created["order"]["id"]) == "cancelled"

    # A failure (exhausted) doesn't use up its key.
    _created(post_promo_order(client, u3, eid, lines((B, 1)), code="JUST-ONE"), "pending")
    key3 = idem_key()
    assert_error(post_promo_order(client, u2, eid, lines((B, 1)), code="JUST-ONE", key=key3), 409,
                 "promo_code_exhausted")
    alt = _created(post_promo_order(client, u2, eid, lines((B, 1)), code="other-code", key=key3), "pending",
                   code="OTHER-CODE")
    r = post_promo_order(client, u2, eid, lines((B, 1)), code="OTHER-CODE", key=key3)
    assert r.status_code == 201 and r.json() == alt, r.text
    assert redemptions(client, tok, oid, eid, one["id"]) == 1
    assert redemptions(client, tok, oid, eid, other["id"]) == 1

    # A free promo order replays the same way.
    full = create_promo(client, tok, oid, eid, code="ON-THE-HOUSE", discount_type="percent", discount_value=100)
    key4 = idem_key()
    fb = _created(post_promo_order(client, u3, eid, lines((B, 2)), code="on-the-house", key=key4), "paid",
                  code="ON-THE-HOUSE")
    r = post_promo_order(client, u3, eid, lines((B, 1), (B, 1)), code="ON-THE-HOUSE", key=key4)
    assert r.status_code == 201 and r.json() == fb, r.text
    assert redemptions(client, tok, oid, eid, full["id"]) == 1
    assert len([o for o in list_me_orders(client, u3) if o["promo_code"] == "ON-THE-HOUSE"]) == 1
    assert reconcile_rows() == []
