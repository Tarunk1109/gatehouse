"""P3 under concurrency: L3, plus refund-vs-refund and release-vs-waitlist races.

Every burst has at least 50 requests, each on its own warmed HTTP connection,
released together by a barrier (conftest.fire_parallel). Each test ends with
scripts/reconcile.sql returning zero rows.

Note (L3): expected totals are computed from API responses only: gross is the
sum of `total_cents` of every order seen paid (a 200 pay, or a free order created
paid), refunded is the sum of `price_cents` of every ticket that ends up void
(the only ways to void a paid ticket are a refund or an event cancellation).
Requests that race the event cancellation may legitimately lose: order creation
404 (event no longer published), pay/cancel/refund 409 invalid_order_state.
Note (refund race): every competing refund contains one common ticket, so at most
one can win; losers get already_refunded, both while the order stays partially refunded
and once the winner refunded every ticket (DECISIONS 73, revised in the contract audit).
Note (waitlist race): promotion runs in the releasing transaction (DECISIONS 81),
so a promoted order is visible as soon as the release returns.
"""

from __future__ import annotations

import random
from collections import Counter

from conftest import (
    order_item,
    assert_error,
    assert_no_5xx,
    assert_order_shape,
    assert_position,
    auth,
    cancel_event,
    cancel_order,
    create_order,
    fire_parallel,
    get_order,
    join_waitlist,
    ledger_all,
    ledger_rows,
    lines,
    list_me_orders,
    map_threads,
    member_remaining,
    owner_with_org,
    paid_order,
    pay_order,
    post_order,
    post_refund,
    public_remaining,
    reconcile_rows,
    register_many,
    register_user,
    sale_event,
    waitlist_position,
    walk_pages,
)


# --------------------------------------------------------------------------
# L3
# --------------------------------------------------------------------------

class Book:
    """What the API told us about every order in the org."""

    def __init__(self):
        self.orders = {}          # order_id -> {"tok", "event", "total", "paid", "tickets"}
        self.refunds = []         # (order_id, event_id, refund object) for every 201

    def created(self, tok, event_id, body):
        o = body["order"]
        self.orders[o["id"]] = {"tok": tok, "event": event_id, "total": o["total_cents"],
                                "paid": o["status"] == "paid", "tickets": body["tickets"]}

    def paid(self, order_id, body):
        rec = self.orders[order_id]
        assert not rec["paid"], f"order {order_id} paid twice"
        rec["paid"] = True
        rec["tickets"] = body["tickets"]


def test_ledger_invariant_load(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    e1, (a1, f1) = sale_event(client, o_tok, oid, [
        {"name": "A1", "price_cents": 1500, "quantity": 40, "max_per_order": 4},
        {"name": "Free1", "price_cents": 0, "quantity": 20, "max_per_order": 3},
    ])
    e2, (a2,) = sale_event(client, o_tok, oid, [{"name": "A2", "price_cents": 2500, "quantity": 30,
                                                 "max_per_order": 4}])
    e3, (a3, b3) = sale_event(client, o_tok, oid, [
        {"name": "A3", "price_cents": 1000, "quantity": 30, "max_per_order": 4},
        {"name": "B3", "price_cents": 300, "quantity": 30, "max_per_order": 4},
    ])
    gone = e3["id"]
    quantities = {a1["id"]: 40, f1["id"]: 20, a2["id"]: 30, a3["id"]: 30, b3["id"]: 30}
    toks = [u[1] for u in register_many(30)]
    rng = random.Random(20261205)
    book = Book()

    def random_lines(event_id):
        q = rng.randint(1, 3)
        if event_id == e1["id"]:
            return rng.choice([lines((a1, q)), lines((f1, rng.randint(1, 3))), lines((a1, q), (f1, 1))])
        if event_id == e2["id"]:
            return lines((a2, q))
        return rng.choice([lines((a3, q)), lines((b3, q)), lines((a3, q), (b3, rng.randint(1, 2)))])

    def create_call(event_id):
        tok = rng.choice(toks)
        items = random_lines(event_id)
        return ("create", event_id, tok), (lambda c: post_order(c, tok, event_id, items))

    def record_create(meta, r, may_404=False):
        _, event_id, tok = meta
        if r.status_code == 201:
            book.created(tok, event_id, r.json())
        elif r.status_code == 404 and may_404:
            assert_error(r, 404, "not_found")
        else:
            assert_error(r, 409, "sold_out")

    events = [e1["id"], e2["id"], gone]

    # Phase 1: 51 concurrent creates across the three events.
    batch = [create_call(events[i % 3]) for i in range(51)]
    results = fire_parallel([fn for _, fn in batch])
    assert_no_5xx(results, "phase 1")
    for (meta, _), r in zip(batch, results):
        record_create(meta, r)
    assert len(book.orders) >= 20, len(book.orders)

    # Phase 2: pay most pending orders, cancel some, more creates (at least 50 requests).
    batch = []
    for order_id, rec in list(book.orders.items()):
        if rec["paid"]:
            continue
        op = rng.choice(["pay", "pay", "pay", "cancel", "leave"])
        if op == "pay":
            batch.append((("pay", order_id), lambda c, o=order_id, t=rec["tok"]: pay_order(c, t, o)))
        elif op == "cancel":
            batch.append((("cancel", order_id), lambda c, o=order_id, t=rec["tok"]: cancel_order(c, t, o)))
    while len(batch) < 60:
        batch.append(create_call(events[len(batch) % 3]))
    results = fire_parallel([fn for _, fn in batch])
    assert_no_5xx(results, "phase 2")
    cancelled = set()
    for (meta, _), r in zip(batch, results):
        if meta[0] == "pay":
            assert r.status_code == 200, r.text
            book.paid(meta[1], r.json())
        elif meta[0] == "cancel":
            assert r.status_code == 200, r.text
            cancelled.add(meta[1])
        else:
            record_create(meta, r)

    # Phase 3: refunds (partial and full) on paid orders, pays and cancels on pending ones,
    # creates everywhere, and one cancellation of event 3, all at once.
    batch = []
    for order_id, rec in list(book.orders.items()):
        if order_id in cancelled:
            continue
        if rec["paid"] and rec["tickets"]:
            op = rng.choice(["full", "partial", "partial", "none"])
            if op == "none":
                continue
            ids = [x["id"] for x in rec["tickets"]] if op == "full" else [rec["tickets"][0]["id"]]
            batch.append((("refund", order_id, rec["event"]),
                          lambda c, o=order_id, ids=ids: post_refund(c, o_tok, oid, o, ids)))
        elif not rec["paid"]:
            op = rng.choice(["pay", "pay", "cancel", "leave"])
            if op == "pay":
                batch.append((("pay", order_id, rec["event"]), lambda c, o=order_id, t=rec["tok"]: pay_order(c, t, o)))
            elif op == "cancel":
                batch.append((("cancel", order_id, rec["event"]),
                              lambda c, o=order_id, t=rec["tok"]: cancel_order(c, t, o)))
    batch.append((("cancel_event", gone), lambda c: cancel_event(c, o_tok, oid, gone)))
    while len(batch) < 70:
        batch.append(create_call(events[len(batch) % 3]))
    rng.shuffle(batch)
    results = fire_parallel([fn for _, fn in batch])
    assert_no_5xx(results, "phase 3")
    for (meta, _), r in zip(batch, results):
        kind = meta[0]
        if kind == "cancel_event":
            assert r.status_code == 200, r.text
        elif kind == "create":
            record_create(meta, r, may_404=(meta[1] == gone))
        else:
            order_id, event_id = meta[1], meta[2]
            in_gone = event_id == gone
            ok = {"refund": 201, "pay": 200, "cancel": 200}[kind]
            if r.status_code == ok:
                if kind == "refund":
                    book.refunds.append((order_id, event_id, r.json()["refund"]))
                elif kind == "pay":
                    book.paid(order_id, r.json())
                else:
                    cancelled.add(order_id)
            else:
                assert in_gone, f"{kind} on a live event failed: {r.status_code} {r.text}"
                # The cancellation voided the paid order's tickets: a refund finds them void.
                assert_error(r, 409, "already_refunded" if kind == "refund" else "invalid_order_state")

    # Phase 4: second refunds on the live events' partially refunded orders, pays of what is
    # still pending there, and creates (at least 50 requests).
    refunded_ids = {tid for _, _, rf in book.refunds for tid in rf["ticket_ids"]}
    batch = []
    for order_id, rec in list(book.orders.items()):
        if rec["event"] == gone or order_id in cancelled:
            continue
        if rec["paid"]:
            left = [x["id"] for x in rec["tickets"] if x["id"] not in refunded_ids]
            if left and len(left) < len(rec["tickets"]):
                batch.append((("refund", order_id, rec["event"]),
                              lambda c, o=order_id, ids=left: post_refund(c, o_tok, oid, o, ids)))
        elif rng.random() < 0.7:
            batch.append((("pay", order_id, rec["event"]), lambda c, o=order_id, t=rec["tok"]: pay_order(c, t, o)))
    while len(batch) < 55:
        batch.append(create_call(events[len(batch) % 2]))
    results = fire_parallel([fn for _, fn in batch])
    assert_no_5xx(results, "phase 4")
    for (meta, _), r in zip(batch, results):
        if meta[0] == "create":
            record_create(meta, r)
        elif meta[0] == "refund":
            assert r.status_code == 201, r.text
            assert r.json()["order"]["status"] == "refunded"
            book.refunds.append((meta[1], meta[2], r.json()["refund"]))
        else:
            assert r.status_code == 200, r.text
            book.paid(meta[1], r.json())

    # Final state of every order, from the API.
    def fetch(item):
        order_id, rec = item
        g = get_order(client, rec["tok"], order_id)
        assert g.status_code == 200, g.text
        return order_id, g.json()

    finals = dict(map_threads(fetch, list(book.orders.items()), workers=16))
    org_listed = [o["id"] for p in walk_pages(client, f"/api/orgs/{oid}/orders", headers=auth(o_tok), limit=100)
                  for o in p["items"]]
    assert sorted(org_listed) == sorted(book.orders)

    held, live = Counter(), Counter()
    for order_id, body in finals.items():
        order, rec = body["order"], book.orders[order_id]
        assert_order_shape(order, event_id=rec["event"])
        assert (order["paid_at"] is not None) == rec["paid"], (order_id, order, rec["paid"])
        if order["status"] == "pending":
            for it in order["items"]:
                held[it["ticket_type_id"]] += it["quantity"]
        for x in body["tickets"]:
            if x["status"] != "void":
                live[x["ticket_type_id"]] += 1
        if rec["event"] == gone:
            assert order["status"] in ("cancelled", "refunded"), order
            assert all(x["status"] == "void" for x in body["tickets"]), body
        elif order_id in cancelled:
            assert order["status"] == "cancelled"

    # Voided tickets on live events are exactly the refunded ones.
    live_void = {x["id"] for oid_, b in finals.items() if book.orders[oid_]["event"] != gone
                 for x in b["tickets"] if x["status"] == "void"}
    live_refunded = {tid for _, ev_id, rf in book.refunds if ev_id != gone for tid in rf["ticket_ids"]}
    assert live_void == live_refunded

    # The ledger agrees with the API, entry by entry and in total.
    entries, summary = ledger_all(client, o_tok, oid)
    expected_gross = sum(rec["total"] for rec in book.orders.values() if rec["paid"])
    void_prices = sum(x["price_cents"] for b in finals.values() for x in b["tickets"] if x["status"] == "void")
    assert summary["gross_cents"] == expected_gross, (summary, expected_gross)
    assert summary["refunded_cents"] == void_prices, (summary, void_prices)
    assert summary["net_cents"] == expected_gross - void_prices

    payments = Counter(e["order_id"] for e in entries if e["type"] == "payment")
    pay_amounts = {e["order_id"]: e["amount_cents"] for e in entries if e["type"] == "payment"}
    want_payments = {o: rec["total"] for o, rec in book.orders.items() if rec["paid"] and rec["total"] > 0}
    assert set(payments.values()) <= {1}, payments
    assert pay_amounts == want_payments
    refund_entries = {e["refund_id"]: e for e in entries if e["type"] == "refund"}
    assert len(refund_entries) == sum(1 for e in entries if e["type"] == "refund")
    for order_id, ev_id, rf in book.refunds:
        e = refund_entries[rf["id"]]
        assert (e["order_id"], e["event_id"], e["amount_cents"]) == (order_id, ev_id, rf["amount_cents"])
    live_entries = [e for e in entries if e["type"] == "refund" and e["event_id"] != gone]
    assert len(live_entries) == sum(1 for _, ev_id, _ in book.refunds if ev_id != gone)
    gone_refunds = sum(e["amount_cents"] for e in entries if e["type"] == "refund" and e["event_id"] == gone)
    gone_void = sum(x["price_cents"] for oid_, b in finals.items() if book.orders[oid_]["event"] == gone
                    for x in b["tickets"] if x["status"] == "void")
    assert gone_refunds == gone_void

    # Inventory: remaining = quantity - held - live tickets on the live events.
    for ev in (e1, e2):
        rem = public_remaining(client, ev["id"])
        for tt_id, left in rem.items():
            assert left == quantities[tt_id] - held[tt_id] - live[tt_id], (tt_id, left, held, live)
            assert left >= 0
        assert member_remaining(client, o_tok, oid, ev["id"]) == rem
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# Refund vs refund on overlapping tickets
# --------------------------------------------------------------------------

def test_refund_overlap_race(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    ev, (tt, other) = sale_event(client, o_tok, oid, [
        {"name": "GA", "price_cents": 1100, "quantity": 50},
        {"name": "VIP", "price_cents": 4000, "quantity": 10},
    ])
    _, b_tok = register_user(client)
    p = paid_order(client, b_tok, ev["id"], lines((tt, 3), (other, 1)))
    pid = p["order"]["id"]
    by_id = {x["id"]: x for x in p["tickets"]}
    ga = [x["id"] for x in p["tickets"] if x["ticket_type_id"] == tt["id"]]
    vip = [x["id"] for x in p["tickets"] if x["ticket_type_id"] == other["id"]]
    common = ga[0]
    sets = [[common], [common, ga[1]], [common, ga[2]], [ga[2], common, ga[1]], [common, vip[0]]]
    rem_before = public_remaining(client, ev["id"])

    # 50 different keys, every set contains `common`, none covers every ticket.
    reqs = [sets[i % len(sets)] for i in range(50)]
    assert all(len(s) < 4 for s in reqs)
    results = fire_parallel([(lambda c, ids=ids: post_refund(c, o_tok, oid, pid, ids)) for ids in reqs])
    assert_no_5xx(results, "overlapping refunds")
    wins = [(ids, r) for ids, r in zip(reqs, results) if r.status_code == 201]
    assert len(wins) == 1, Counter(r.status_code for r in results)
    for r in results:
        if r.status_code != 201:
            assert_error(r, 409, "already_refunded")
    won_ids, won = wins[0]
    refund = won.json()["refund"]
    assert set(refund["ticket_ids"]) == set(won_ids)
    assert refund["amount_cents"] == sum(by_id[i]["price_cents"] for i in won_ids)
    assert won.json()["order"]["status"] == "partially_refunded"

    g = get_order(client, b_tok, pid).json()
    assert {x["id"] for x in g["tickets"] if x["status"] == "void"} == set(won_ids)
    assert ledger_rows(pid) == sorted([("payment", 7300), ("refund", refund["amount_cents"])])
    rem = public_remaining(client, ev["id"])
    released = Counter(by_id[i]["ticket_type_id"] for i in won_ids)
    assert rem == {k: v + released.get(k, 0) for k, v in rem_before.items()}

    # Full refunds racing: one wins, the rest find the tickets already void.
    p2 = paid_order(client, b_tok, ev["id"], lines((tt, 2)))
    p2_id, all_ids = p2["order"]["id"], [x["id"] for x in p2["tickets"]]
    reqs = [all_ids if i % 2 == 0 else list(reversed(all_ids)) for i in range(50)]
    results = fire_parallel([(lambda c, ids=ids: post_refund(c, o_tok, oid, p2_id, ids)) for ids in reqs])
    assert_no_5xx(results, "full refunds")
    ok = [r for r in results if r.status_code == 201]
    assert len(ok) == 1, Counter(r.status_code for r in results)
    for r in results:
        if r.status_code != 201:
            assert_error(r, 409, "already_refunded")
    assert ok[0].json()["order"]["status"] == "refunded"
    assert ok[0].json()["refund"]["amount_cents"] == 2200
    assert ledger_rows(p2_id) == [("payment", 2200), ("refund", 2200)]
    entries, summary = ledger_all(client, o_tok, oid)
    assert summary == {"gross_cents": 9500, "refunded_cents": refund["amount_cents"] + 2200,
                       "net_cents": 9500 - refund["amount_cents"] - 2200,
                       "fees_cents": 0, "tax_cents": 0}
    assert sum(1 for e in entries if e["type"] == "refund") == 2
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# Release vs waitlist
# --------------------------------------------------------------------------

def test_waitlist_release_race(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    ev, (tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1000, "quantity": 10, "max_per_order": 1}])
    eid, tid = ev["id"], tt["id"]
    users = register_many(50)
    holders, waiters, snipers = users[:10], users[10:40], users[40:]

    held = [create_order(client, tok, eid, lines((tt, 1)))["order"] for _, tok in holders]
    assert public_remaining(client, eid) == {tid: 0}

    # 30 concurrent joins: positions are exactly 1..30.
    results = fire_parallel([(lambda c, tok=tok: join_waitlist(c, tok, eid, tid)) for _, tok in waiters])
    assert_no_5xx(results, "joins")
    positions = [assert_position(r, 201) for r in results]
    assert sorted(positions) == list(range(1, 31)), positions
    queue = [w for _, w in sorted(zip(positions, waiters), key=lambda x: x[0])]
    for i, (_, tok) in enumerate(queue):
        assert waitlist_position(client, tok, eid, tid) == i + 1

    def snipe_and_read(n_snipes, n_reads):
        calls, kinds = [], []
        for i in range(n_snipes):
            tok = snipers[i % len(snipers)][1]
            calls.append(lambda c, tok=tok: post_order(c, tok, eid, lines((tt, 1))))
            kinds.append("snipe")
        for _ in range(n_reads):
            calls.append(lambda c: c.get(f"/api/events/{eid}"))
            kinds.append("read")
        return calls, kinds

    def check_wave(kinds, results, ok_kinds):
        assert_no_5xx(results, "wave")
        for k, r in zip(kinds, results):
            if k == "snipe":
                assert_error(r, 409, "sold_out")
            elif k == "read":
                assert r.status_code == 200, r.text
                assert {x["id"]: x["remaining"] for x in r.json()["ticket_types"]} == {tid: 0}
            else:
                assert r.status_code == ok_kinds[k], (k, r.status_code, r.text)

    def promoted_orders(group):
        out = []
        for user, tok in group:
            os_ = list_me_orders(client, tok)
            assert len(os_) == 1, (user["id"], os_)
            o = os_[0]
            assert_order_shape(o, event_id=eid, user_id=user["id"])
            assert o["items"] == [order_item(tid, 1, 1000)]
            out.append(o)
        return out

    def assert_queue(promoted_count):
        for user, tok in queue[promoted_count:]:
            assert list_me_orders(client, tok) == [], user["id"]
        assert [waitlist_position(client, tok, eid, tid) for _, tok in queue[promoted_count:]] == \
            list(range(1, 30 - promoted_count + 1))
        assert [waitlist_position(client, tok, eid, tid) for _, tok in queue[:promoted_count]] == \
            [None] * promoted_count
        assert public_remaining(client, eid) == {tid: 0}
        assert member_remaining(client, o_tok, oid, eid) == {tid: 0}

    # Wave A: all 10 holders cancel at once, with 30 snipers and 10 public reads.
    calls = [(lambda c, o=o["id"], tok=tok: cancel_order(c, tok, o)) for o, (_, tok) in zip(held, holders)]
    kinds = ["cancel"] * 10
    more, more_kinds = snipe_and_read(30, 10)
    results = fire_parallel(calls + more)
    check_wave(kinds + more_kinds, results, {"cancel": 200})
    first = promoted_orders(queue[:10])
    assert all(o["status"] == "pending" for o in first)
    assert len({o["id"] for o in first}) == 10
    assert_queue(10)

    # Wave B: the first five promoted pay, the next five cancel, with 35 snipers and 5 reads.
    calls = [(lambda c, o=o["id"], tok=tok: pay_order(c, tok, o)) for o, (_, tok) in zip(first[:5], queue[:5])]
    calls += [(lambda c, o=o["id"], tok=tok: cancel_order(c, tok, o)) for o, (_, tok) in zip(first[5:], queue[5:10])]
    kinds = ["pay"] * 5 + ["cancel"] * 5
    more, more_kinds = snipe_and_read(35, 5)
    results = fire_parallel(calls + more)
    check_wave(kinds + more_kinds, results, {"pay": 200, "cancel": 200})
    paid_tickets = [r.json()["tickets"] for r in results[:5]]
    second = promoted_orders(queue[10:15])
    assert all(o["status"] == "pending" for o in second)
    assert_queue(15)

    # Wave C: five refunds of the paid promotions at once, with 40 snipers and 5 reads.
    calls = [(lambda c, o=o["id"], ts=ts: post_refund(c, o_tok, oid, o, ts)) for o, ts in zip(first[:5], paid_tickets)]
    kinds = ["refund"] * 5
    more, more_kinds = snipe_and_read(40, 5)
    results = fire_parallel(calls + more)
    check_wave(kinds + more_kinds, results, {"refund": 201})
    third = promoted_orders(queue[15:20])
    assert all(o["status"] == "pending" for o in third)
    assert_queue(20)

    # Everyone promoted exactly once, first come first served.
    statuses = [[o["status"] for o in list_me_orders(client, tok)] for _, tok in queue]
    assert statuses == [["refunded"]] * 5 + [["cancelled"]] * 5 + [["pending"]] * 10 + [[]] * 10
    all_ids = [o["id"] for o in first + second + third]
    assert len(set(all_ids)) == 20
    for _, tok in snipers:
        assert list_me_orders(client, tok) == []
    assert reconcile_rows() == []
