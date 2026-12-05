"""Orders under concurrency: D12, D13, D17, plus a mixed create/pay/cancel run.

Every request in a burst has its own warmed HTTP connection and all of them are
released together by a barrier. Each test ends by running scripts/reconcile.sql,
which must return zero rows.

Note (D12, D17): the bursts use 50 parallel requests (the task asked for at least
20; the suite rule is at least 50).
"""

from __future__ import annotations

import random
from collections import Counter

import httpx

from conftest import (
    DECLINED_CARD,
    GOOD_CARD,
    assert_error,
    assert_order_shape,
    auth,
    create_order,
    db_ticket_count,
    get_order,
    idem_key,
    ledger_rows,
    lines,
    map_threads,
    member_remaining,
    new_client,
    owner_with_org,
    pay_order,
    cancel_order,
    post_order,
    psql,
    public_remaining,
    reconcile_rows,
    register_many,
    register_user,
    run_parallel,
    sale_event,
    walk_pages,
    UUID4_RE,
)


def _raise_nofile(want: int = 4096) -> None:
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft != resource.RLIM_INFINITY and soft < want:
            target = want if hard == resource.RLIM_INFINITY else min(want, hard)
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except Exception:
        pass


def _fire(calls) -> list:
    """Run each fn(client) on its own warmed client, all released at once.

    Returns a list (same order) of httpx.Response or the raised exception.
    """
    _raise_nofile()
    clients = [new_client(timeout=90.0) for _ in calls]
    try:
        map_threads(lambda c: c.get("/api/health"), clients, workers=32)

        def run(c, fn):
            try:
                return fn(c)
            except Exception as exc:  # reported by _assert_sane
                return exc

        return run_parallel(run, list(zip(clients, calls)))
    finally:
        for c in clients:
            c.close()


def _assert_sane(results, label: str) -> None:
    errors = [r for r in results if not isinstance(r, httpx.Response)]
    assert not errors, f"{label}: {len(errors)} requests raised, e.g. {errors[0]!r}"
    bad = [r for r in results if r.status_code >= 500]
    assert not bad, f"{label}: {len(bad)} 5xx responses, e.g. {bad[0].status_code} {bad[0].text[:300]}"


def _ids_sql(ids) -> str:
    for i in ids:
        assert UUID4_RE.match(i), i
    return ",".join(f"'{i}'" for i in ids)


def _counts(table: str, ids, where: str = "") -> dict:
    """{order_id: count} for rows of `table` with order_id in ids."""
    if not ids:
        return {}
    out = psql(f"SELECT order_id, count(*) FROM {table} WHERE order_id IN ({_ids_sql(ids)}) {where} "
               "GROUP BY order_id")
    res = {}
    for line in out.splitlines():
        if line.strip():
            oid, n = line.split("|")
            res[oid] = int(n)
    return res


def _payment_sums(ids) -> dict:
    if not ids:
        return {}
    out = psql(f"SELECT order_id, count(*), sum(amount_cents) FROM ledger_entries "
               f"WHERE type = 'payment' AND order_id IN ({_ids_sql(ids)}) GROUP BY order_id")
    res = {}
    for line in out.splitlines():
        if line.strip():
            oid, n, s = line.split("|")
            res[oid] = (int(n), int(s))
    return res


# --------------------------------------------------------------------------
# D13
# --------------------------------------------------------------------------

def test_no_oversell_200_clients(client):
    _, tok, org = owner_with_org(client)
    ev, (tt,) = sale_event(client, tok, org["id"], [{"price_cents": 1500, "quantity": 50, "max_per_order": 1}])
    eid = ev["id"]
    users = register_many(200)

    results = _fire([
        (lambda c, ut=ut: post_order(c, ut, eid, lines((tt, 1))))
        for _, ut in users
    ])
    _assert_sane(results, "create")
    winners = [(users[i], r.json()) for i, r in enumerate(results) if r.status_code == 201]
    losers = [r for r in results if r.status_code != 201]
    assert len(winners) == 50, Counter(r.status_code for r in results)
    assert len(losers) == 150
    for r in losers:
        assert_error(r, 409, "sold_out")
    for (u, _), body in winners:
        assert_order_shape(body["order"], status="pending", event_id=eid, user_id=u["id"])
        assert body["order"]["items"] == [{"ticket_type_id": tt["id"], "quantity": 1, "unit_price_cents": 1500}]
    order_ids = [b["order"]["id"] for _, b in winners]
    assert len(set(order_ids)) == 50

    assert public_remaining(client, eid) == {tt["id"]: 0}
    assert member_remaining(client, tok, org["id"], eid) == {tt["id"]: 0}
    listed = [o for p in walk_pages(client, f"/api/orgs/{org['id']}/orders", headers=auth(tok), limit=100)
              for o in p["items"]]
    assert sorted(o["id"] for o in listed) == sorted(order_ids)
    assert {o["status"] for o in listed} == {"pending"}

    # Pay all 50 at once.
    tokens = {b["order"]["id"]: u[1] for u, b in winners}
    paid = _fire([(lambda c, o=o: pay_order(c, tokens[o], o)) for o in order_ids])
    _assert_sane(paid, "pay")
    assert [r.status_code for r in paid] == [200] * 50, Counter(r.status_code for r in paid)
    for r in paid:
        assert r.json()["order"]["status"] == "paid" and len(r.json()["tickets"]) == 1

    assert public_remaining(client, eid) == {tt["id"]: 0}
    assert sum(_counts("tickets", order_ids).values()) == 50
    sums = _payment_sums(order_ids)
    assert len(sums) == 50 and all(v == (1, 1500) for v in sums.values()), sums
    _, late_tok = register_user(client)
    assert_error(post_order(client, late_tok, eid, lines((tt, 1))), 409, "sold_out")

    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# D12
# --------------------------------------------------------------------------

def test_idem_race(client):
    _, tok, org = owner_with_org(client)
    ev, (a, b) = sale_event(client, tok, org["id"], [
        {"name": "A", "price_cents": 1000, "quantity": 30},
        {"name": "B", "price_cents": 500, "quantity": 30},
    ])
    eid = ev["id"]
    _, b_tok = register_user(client)

    # 50 identical requests with one key: one order, every response identical.
    key = idem_key()
    results = _fire([(lambda c: post_order(c, b_tok, eid, lines((a, 2)), key=key)) for _ in range(50)])
    _assert_sane(results, "same key")
    assert [r.status_code for r in results] == [201] * 50, Counter(r.status_code for r in results)
    bodies = [r.json() for r in results]
    assert len({bd["order"]["id"] for bd in bodies}) == 1
    assert all(bd == bodies[0] for bd in bodies)
    mine = [o for p in walk_pages(client, "/api/me/orders", headers=auth(b_tok)) for o in p["items"]]
    assert [o["id"] for o in mine] == [bodies[0]["order"]["id"]]
    assert public_remaining(client, eid) == {a["id"]: 28, b["id"]: 30}

    # One key, two different bodies racing: exactly one order; the losing body gets 409.
    key2 = idem_key()
    calls = []
    for i in range(50):
        items = lines((a, 1)) if i % 2 == 0 else lines((b, 1))
        calls.append(lambda c, items=items: post_order(c, b_tok, eid, items, key=key2))
    results = _fire(calls)
    _assert_sane(results, "same key, two bodies")
    ok = [(i, r) for i, r in enumerate(results) if r.status_code == 201]
    assert ok, Counter(r.status_code for r in results)
    winner_parity = ok[0][0] % 2
    assert len({r.json()["order"]["id"] for _, r in ok}) == 1
    for i, r in enumerate(results):
        if i % 2 == winner_parity:
            assert r.status_code == 201, r.text
            assert r.json() == ok[0][1].json()
        else:
            assert_error(r, 409, "idempotency_conflict")
    mine = [o for p in walk_pages(client, "/api/me/orders", headers=auth(b_tok)) for o in p["items"]]
    assert len(mine) == 2
    want = {a["id"]: 27, b["id"]: 30} if winner_parity == 0 else {a["id"]: 28, b["id"]: 29}
    assert public_remaining(client, eid) == want

    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# D17
# --------------------------------------------------------------------------

def test_double_pay_race(client):
    _, tok, org = owner_with_org(client)
    ev, (tt,) = sale_event(client, tok, org["id"], [{"price_cents": 1500, "quantity": 100}])
    eid = ev["id"]
    _, b_tok = register_user(client)

    # 50 concurrent pays of one pending order: one 200, 49 invalid_order_state.
    oid = create_order(client, b_tok, eid, lines((tt, 3)))["order"]["id"]
    results = _fire([(lambda c: pay_order(c, b_tok, oid)) for _ in range(50)])
    _assert_sane(results, "double pay")
    ok = [r for r in results if r.status_code == 200]
    assert len(ok) == 1, Counter(r.status_code for r in results)
    for r in results:
        if r.status_code != 200:
            assert_error(r, 409, "invalid_order_state")
    assert ledger_rows(oid) == [("payment", 4500)]
    assert db_ticket_count(oid) == 3
    g = get_order(client, b_tok, oid).json()
    assert g == ok[0].json() and len(g["tickets"]) == 3
    assert_error(pay_order(client, b_tok, oid), 409, "invalid_order_state")
    assert ledger_rows(oid) == [("payment", 4500)]

    # Good and declined cards racing: still exactly one charge.
    oid2 = create_order(client, b_tok, eid, lines((tt, 2)))["order"]["id"]
    cards = [GOOD_CARD if i % 2 == 0 else DECLINED_CARD for i in range(50)]
    results = _fire([(lambda c, card=card: pay_order(c, b_tok, oid2, card)) for card in cards])
    _assert_sane(results, "good vs declined")
    assert sum(r.status_code == 200 for r in results) == 1, Counter(r.status_code for r in results)
    for card, r in zip(cards, results):
        if r.status_code == 200:
            assert card == GOOD_CARD
        elif card == GOOD_CARD:
            assert_error(r, 409, "invalid_order_state")
        else:
            assert r.status_code in (402, 409), r.text
            assert_error(r, r.status_code, "payment_declined" if r.status_code == 402 else "invalid_order_state")
    assert ledger_rows(oid2) == [("payment", 3000)]
    assert db_ticket_count(oid2) == 2

    # Pay racing cancel: exactly one wins, and the end state matches the winner.
    for _ in range(3):
        before = public_remaining(client, eid)[tt["id"]]
        o = create_order(client, b_tok, eid, lines((tt, 2)))["order"]["id"]
        ops = ["pay" if i % 2 == 0 else "cancel" for i in range(50)]
        results = _fire([
            (lambda c, op=op: pay_order(c, b_tok, o) if op == "pay" else cancel_order(c, b_tok, o))
            for op in ops
        ])
        _assert_sane(results, "pay vs cancel")
        wins = [(op, r) for op, r in zip(ops, results) if r.status_code == 200]
        assert len(wins) == 1, Counter((op, r.status_code) for op, r in zip(ops, results))
        for op, r in zip(ops, results):
            if r.status_code != 200:
                assert_error(r, 409, "invalid_order_state")
        final = get_order(client, b_tok, o).json()
        if wins[0][0] == "pay":
            assert final["order"]["status"] == "paid" and len(final["tickets"]) == 2
            assert ledger_rows(o) == [("payment", 3000)]
            assert public_remaining(client, eid)[tt["id"]] == before - 2
        else:
            assert final["order"]["status"] == "cancelled" and final["tickets"] == []
            assert ledger_rows(o) == [] and db_ticket_count(o) == 0
            assert public_remaining(client, eid)[tt["id"]] == before

    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# Mixed load: create / pay / decline / cancel on overlapping ticket types
# --------------------------------------------------------------------------

def test_concurrent_buy_pay_cancel_mix(client):
    _, tok, org = owner_with_org(client)
    ev, (a, b, f) = sale_event(client, tok, org["id"], [
        {"name": "A", "price_cents": 1000, "quantity": 40, "max_per_order": 5},
        {"name": "B", "price_cents": 2500, "quantity": 30, "max_per_order": 5},
        {"name": "Free", "price_cents": 0, "quantity": 20, "max_per_order": 3},
    ])
    eid = ev["id"]
    tts = {a["id"]: a, b["id"]: b, f["id"]: f}
    users = register_many(60)
    toks = [u[1] for u in users]

    def random_lines(rng):
        qa, qb = rng.randint(1, 3), rng.randint(1, 3)
        shape = rng.choice(["ab", "ba", "a", "b", "free", "aba", "bab"])
        return {
            "ab": lines((a, qa), (b, qb)),
            "ba": lines((b, qb), (a, qa)),
            "a": lines((a, qa)),
            "b": lines((b, qb)),
            "free": lines((f, rng.randint(1, 3))),
            "aba": lines((a, 1), (b, qb), (a, 1)),
            "bab": lines((b, 1), (a, qa), (b, 1)),
        }[shape]

    # Phase 1: 60 concurrent creates with lines in varying order.
    rngs = [random.Random(1000 + i) for i in range(60)]
    results = _fire([(lambda c, t=t, it=random_lines(rngs[i]): post_order(c, t, eid, it))
                     for i, t in enumerate(toks)])
    _assert_sane(results, "phase 1")
    created = {}  # order_id -> token
    for i, r in enumerate(results):
        if r.status_code == 201:
            created[r.json()["order"]["id"]] = toks[i]
        else:
            assert_error(r, 409, "sold_out")
    assert created, "no order was created"

    # Phase 2: actions on every pending order, racing a second wave of creates.
    pending = [o for o in created if get_order(client, created[o], o).json()["order"]["status"] == "pending"]
    calls, kinds = [], []
    rng = random.Random(7)
    for o in pending:
        t = created[o]
        op = rng.choice(["pay", "cancel", "declined", "pay+cancel", "pay+pay", "none"])
        if op == "none":
            continue
        for part in op.split("+"):
            if part == "pay":
                calls.append(lambda c, t=t, o=o: pay_order(c, t, o))
            elif part == "cancel":
                calls.append(lambda c, t=t, o=o: cancel_order(c, t, o))
            else:
                calls.append(lambda c, t=t, o=o: pay_order(c, t, o, DECLINED_CARD))
            kinds.append((op, part, o))
    wave = [random.Random(5000 + i) for i in range(60)]
    for i, t in enumerate(toks):
        calls.append(lambda c, t=t, it=random_lines(wave[i]): post_order(c, t, eid, it))
        kinds.append(("create", "create", t))
    results = _fire(calls)
    _assert_sane(results, "phase 2")

    per_order = {}
    for (op, part, ref), r in zip(kinds, results):
        if op == "create":
            if r.status_code == 201:
                created[r.json()["order"]["id"]] = ref
            else:
                assert_error(r, 409, "sold_out")
            continue
        per_order.setdefault(ref, []).append((op, part, r))
    for o, entries in per_order.items():
        op = entries[0][0]
        codes = [r.status_code for _, _, r in entries]
        if op in ("pay", "cancel"):
            assert codes == [200], (op, entries[0][2].text)
        elif op == "declined":
            assert_error(entries[0][2], 402, "payment_declined")
        else:  # two racing actions on one order: exactly one wins
            assert sorted(codes) == [200, 409], (op, [r.text for _, _, r in entries])
            for _, _, r in entries:
                if r.status_code == 409:
                    assert_error(r, 409, "invalid_order_state")

    # Phase 3: every order's final state agrees with inventory, tickets and the ledger.
    finals = {}
    for o, t in created.items():
        g = get_order(client, t, o)
        assert g.status_code == 200, g.text
        finals[o] = g.json()
    used = Counter()
    for o, body in finals.items():
        order = body["order"]
        assert_order_shape(order, event_id=eid)
        assert order["status"] in ("pending", "paid", "cancelled"), order
        if order["status"] in ("pending", "paid"):
            for it in order["items"]:
                used[it["ticket_type_id"]] += it["quantity"]
        want_tickets = sum(i["quantity"] for i in order["items"]) if order["status"] == "paid" else 0
        assert len(body["tickets"]) == want_tickets, body
    remaining = public_remaining(client, eid)
    for tt_id, tt in tts.items():
        assert remaining[tt_id] == tt["quantity"] - used[tt_id], (tt["name"], remaining, used)
        assert remaining[tt_id] >= 0
    assert member_remaining(client, tok, org["id"], eid) == remaining

    ids = list(finals)
    tickets = _counts("tickets", ids)
    sums = _payment_sums(ids)
    for o, body in finals.items():
        order = body["order"]
        paid = order["status"] == "paid"
        assert tickets.get(o, 0) == (sum(i["quantity"] for i in order["items"]) if paid else 0), o
        if paid and order["total_cents"] > 0:
            assert sums.get(o) == (1, order["total_cents"]), (o, sums.get(o))
        else:
            assert o not in sums, (o, sums.get(o))

    listed = [x["id"] for p in walk_pages(client, f"/api/orgs/{org['id']}/orders", headers=auth(tok), limit=100)
              for x in p["items"]]
    assert sorted(listed) == sorted(ids)

    assert reconcile_rows() == []
