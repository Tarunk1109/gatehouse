"""Promo codes under concurrency (Addendum B section 1, slice PB2): PC9.

Every burst has at least 50 requests, each on its own warmed HTTP connection,
released together by a barrier (conftest.fire_parallel). The test ends with
scripts/reconcile.sql returning zero rows.

Invariants checked:
- `redemptions` never exceeds `max_redemptions`, including in list reads taken during a burst;
- a user never holds two pending-or-paid orders with the same code;
- the final `redemptions` equals the number of orders with that code that are
  pending or paid (DECISIONS 101), and a free slot can really be used.

Note (PC9): a pay after `expires_at` expires the order inline and returns 409
invalid_order_state (DECISIONS 45); the sweeper may get there first, with the same
response. Either way the redemption is released (DECISIONS 101).
Note (PC9): the same key sent concurrently with the same body returns the same 201
to every request and counts one redemption (spec idempotency, DECISIONS 42, 102).
"""

from __future__ import annotations

from collections import Counter

from conftest import (
    assert_error,
    assert_no_5xx,
    assert_order_shape,
    auth,
    backdate_order,
    cancel_order,
    create_promo,
    fire_parallel,
    get_order,
    idem_key,
    lines,
    list_me_orders,
    map_threads,
    new_client,
    owner_with_org,
    pay_order,
    poll_until,
    post_promo_order,
    promo_url,
    public_remaining,
    reconcile_rows,
    redemptions,
    register_many,
    sale_event,
)

ACTIVE = {"pending", "paid", "partially_refunded", "refunded"}


def _status_of(client, tok, order_id) -> str:
    r = get_order(client, tok, order_id)
    assert r.status_code == 200, r.text
    return r.json()["order"]["status"]


def _active_with_code(tok, event_id, code) -> list[dict]:
    with new_client() as c:
        return [o for o in list_me_orders(c, tok)
                if o["event_id"] == event_id and o["promo_code"] == code and o["status"] in ACTIVE]


def test_promo_redemption_race(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    users = register_many(55)
    toks = [u[1] for u in users]

    # ------------------------------------------------------------------
    # 1. 55 users, one order each, one code with max_redemptions=5.
    # ------------------------------------------------------------------
    ev1, (t1,) = sale_event(client, o_tok, oid, [{"name": "T1", "price_cents": 1000, "quantity": 500}])
    e1 = ev1["id"]
    p1 = create_promo(client, o_tok, oid, e1, code="RACE-MAX5", discount_type="percent",
                      discount_value=20, max_redemptions=5)
    results = fire_parallel([lambda c, tk=tk: post_promo_order(c, tk, e1, lines((t1, 1)), code="race-max5")
                             for tk in toks])
    assert_no_5xx(results, "max 5")
    counts = Counter(r.status_code for r in results)
    assert counts == {201: 5, 409: 50}, counts
    winners = []
    for tk, r in zip(toks, results):
        if r.status_code == 201:
            o = r.json()["order"]
            assert_order_shape(o, status="pending", event_id=e1)
            assert o["promo_code"] == "RACE-MAX5" and o["discount_cents"] == 200 and o["total_cents"] == 800
            winners.append(tk)
        else:
            assert_error(r, 409, "promo_code_exhausted")
    assert len(set(winners)) == 5
    assert redemptions(client, o_tok, oid, e1, p1["id"]) == 5
    assert public_remaining(client, e1) == {t1["id"]: 495}
    for tk in toks:
        mine = _active_with_code(tk, e1, "RACE-MAX5")
        assert len(mine) == (1 if tk in winners else 0), mine

    # ------------------------------------------------------------------
    # 2. Three users each send 20 orders with the same code and different keys (one
    #    wins per user); a fourth sends 10 copies of one key (one order, replayed).
    # ------------------------------------------------------------------
    ev2, (t2,) = sale_event(client, o_tok, oid, [{"name": "T2", "price_cents": 1500, "quantity": 500}])
    e2 = ev2["id"]
    p2 = create_promo(client, o_tok, oid, e2, code="RACE-ONCE", discount_type="amount", discount_value=250)
    racers = toks[:3]
    same_key_tok, same_key = toks[3], idem_key("same")
    calls, owners = [], []
    for tk in racers:
        for i in range(20):
            code = "race-once" if i % 2 else "RACE-ONCE"
            calls.append(lambda c, tk=tk, code=code: post_promo_order(c, tk, e2, lines((t2, 1)), code=code))
            owners.append(tk)
    for _ in range(10):
        calls.append(lambda c: post_promo_order(c, same_key_tok, e2, lines((t2, 2)), code="Race-Once",
                                                key=same_key))
        owners.append(same_key_tok)
    assert len(calls) == 70
    results = fire_parallel(calls)
    assert_no_5xx(results, "once per user")
    for tk in racers:
        mine = [r for r, ow in zip(results, owners) if ow == tk]
        assert Counter(r.status_code for r in mine) == {201: 1, 409: 19}, Counter(r.status_code for r in mine)
        for r in mine:
            if r.status_code == 201:
                assert r.json()["order"]["promo_code"] == "RACE-ONCE"
                assert r.json()["order"]["discount_cents"] == 250
            else:
                assert_error(r, 409, "promo_code_already_used")
        assert len(_active_with_code(tk, e2, "RACE-ONCE")) == 1
    dup = [r for r, ow in zip(results, owners) if ow == same_key_tok]
    assert [r.status_code for r in dup] == [201] * 10, Counter(r.status_code for r in dup)
    assert all(r.json() == dup[0].json() for r in dup)
    assert dup[0].json()["order"]["discount_cents"] == 500
    assert [o["id"] for o in _active_with_code(same_key_tok, e2, "RACE-ONCE")] == [dup[0].json()["order"]["id"]]
    assert redemptions(client, o_tok, oid, e2, p2["id"]) == 4
    assert public_remaining(client, e2) == {t2["id"]: 500 - 3 - 2}

    # ------------------------------------------------------------------
    # 3. Releases (cancel, expiry) racing new orders, max_redemptions=5.
    # ------------------------------------------------------------------
    ev3, (t3,) = sale_event(client, o_tok, oid, [{"name": "T3", "price_cents": 2000, "quantity": 500}])
    e3 = ev3["id"]
    p3 = create_promo(client, o_tok, oid, e3, code="RACE-CHURN", max_redemptions=5)
    code3 = "RACE-CHURN"
    holders, newcomers = toks[:5], toks[5:]
    held = {}
    for tk in holders:
        r = post_promo_order(client, tk, e3, lines((t3, 1)), code=code3)
        assert r.status_code == 201, r.text
        held[tk] = r.json()["order"]["id"]
    assert redemptions(client, o_tok, oid, e3, p3["id"]) == 5
    assert_error(post_promo_order(client, newcomers[0], e3, lines((t3, 1)), code=code3), 409,
                 "promo_code_exhausted")
    for tk in holders[3:]:
        backdate_order(held[tk])

    def list_call(c):
        return c.get(promo_url(oid, e3), params={"limit": 100}, headers=auth(o_tok))

    calls, kinds = [], []
    for tk in holders[:3]:
        calls.append(lambda c, tk=tk: cancel_order(c, tk, held[tk]))
        kinds.append(("cancel", tk))
    for tk in holders[3:]:
        calls.append(lambda c, tk=tk: pay_order(c, tk, held[tk]))
        kinds.append(("pay", tk))
    for tk in newcomers:
        calls.append(lambda c, tk=tk: post_promo_order(c, tk, e3, lines((t3, 1)), code=code3))
        kinds.append(("new", tk))
    for _ in range(5):
        calls.append(list_call)
        kinds.append(("list", None))
    assert len(calls) == 60
    results = fire_parallel(calls)
    assert_no_5xx(results, "release vs new, wave 1")

    live = {}                       # tok -> order id of a pending order with the code
    for (kind, tk), r in zip(kinds, results):
        if kind == "cancel":
            assert r.status_code == 200 and r.json()["order"]["status"] == "cancelled", r.text
        elif kind == "pay":
            assert_error(r, 409, "invalid_order_state")
        elif kind == "new":
            if r.status_code == 201:
                assert r.json()["order"]["promo_code"] == code3
                live[tk] = r.json()["order"]["id"]
            else:
                assert_error(r, 409, "promo_code_exhausted")
        else:
            assert r.status_code == 200, r.text
            (pr,) = [p for p in r.json()["items"] if p["id"] == p3["id"]]
            assert 0 <= pr["redemptions"] <= 5, pr
    assert len(live) <= 5, len(live)
    for tk in holders[3:]:
        poll_until(lambda tk=tk: ((s := _status_of(client, tk, held[tk])) == "expired", s), timeout=15)
    assert redemptions(client, o_tok, oid, e3, p3["id"]) == len(live)

    # Wave 2: cancel some winners while the losers and the released holders retry.
    cancel_now = list(live)[: (len(live) + 1) // 2]
    retry = [tk for tk in newcomers if tk not in live] + holders
    calls, kinds = [], []
    for tk in cancel_now:
        calls.append(lambda c, tk=tk: cancel_order(c, tk, live[tk]))
        kinds.append(("cancel", tk))
    for tk in retry:
        calls.append(lambda c, tk=tk: post_promo_order(c, tk, e3, lines((t3, 1)), code=code3))
        kinds.append(("new", tk))
    for _ in range(3):
        calls.append(list_call)
        kinds.append(("list", None))
    assert len(calls) >= 50, len(calls)
    results = fire_parallel(calls)
    assert_no_5xx(results, "release vs new, wave 2")
    for (kind, tk), r in zip(kinds, results):
        if kind == "cancel":
            assert r.status_code == 200, r.text
            del live[tk]
        elif kind == "new":
            if r.status_code == 201:
                assert tk not in live
                live[tk] = r.json()["order"]["id"]
            else:
                assert_error(r, 409, "promo_code_exhausted")
        else:
            assert r.status_code == 200, r.text
            (pr,) = [p for p in r.json()["items"] if p["id"] == p3["id"]]
            assert 0 <= pr["redemptions"] <= 5, pr
    assert len(live) <= 5, len(live)

    # The count matches the orders that hold the code, per user at most one.
    per_user = map_threads(lambda tk: _active_with_code(tk, e3, code3), toks, workers=8)
    active = {tk: orders for tk, orders in zip(toks, per_user) if orders}
    assert all(len(v) == 1 for v in active.values()), active
    assert {tk: v[0]["id"] for tk, v in active.items()} == live
    assert redemptions(client, o_tok, oid, e3, p3["id"]) == len(live)

    # Every free slot can really be used, and then the code is exhausted.
    spare = [tk for tk in toks if tk not in live]
    while len(live) < 5:
        tk = spare.pop()
        r = post_promo_order(client, tk, e3, lines((t3, 1)), code=code3)
        assert r.status_code == 201, r.text
        live[tk] = r.json()["order"]["id"]
    assert redemptions(client, o_tok, oid, e3, p3["id"]) == 5
    assert_error(post_promo_order(client, spare.pop(), e3, lines((t3, 1)), code=code3), 409,
                 "promo_code_exhausted")
    assert public_remaining(client, e3) == {t3["id"]: 500 - 5}

    assert reconcile_rows() == []
