"""Ticket transfers under concurrency (Addendum B section 4 "Races"): TR7.

Each race runs over many fresh tickets. A burst fires one pair of competing requests
per ticket (25 pairs = 50 requests), every request on its own warmed connection,
all released together by a barrier (conftest.fire_parallel). Each race runs two
bursts, so at least 50 rounds per race. Then 50 parallel transfers of one ticket by
its holder. Never a 5xx; reconcile.sql returns zero rows at the end.

Expected outcomes (spec "Races", DECISIONS 107):
(a) transfer vs check-in with the old code: check-in 200 and transfer 409
    ticket_checked_in, or transfer 200 and check-in 404.
(b) transfer vs refund: the refund always succeeds (201); the transfer is either
    409 ticket_void (refund first) or 200 (transfer first, then refunded). Either way
    the ticket ends void.
(c) two transfers of one ticket to different recipients: exactly one 200, the other
    404 (its caller is no longer the holder); the holder is the winner's recipient.
Final state is read from the org owner's GET /orders/{id}, which shows every ticket
with its current code (DECISIONS 110).
Note: within one burst the 25 refunds hit the same order; they serialize on the
order lock and must all succeed, each refunding its own ticket.
"""

from __future__ import annotations

from collections import Counter

from conftest import (
    assert_error,
    assert_no_5xx,
    assert_refund_shape,
    assert_ticket_body,
    assert_ticket_shape,
    check_in,
    db_ticket_code,
    fire_parallel,
    get_order,
    ledger_rows,
    lines,
    new_member,
    owner_with_org,
    paid_order,
    post_refund,
    post_transfer,
    reconcile_rows,
    register_user,
    sale_event,
    unique_email,
)

PAIRS_PER_BURST = 25
BURSTS = 2
PRICE, FEE, BPS = 1000, 100, 1000
TAX = 110           # (1000 + 100) * 1000 / 10000
PARALLEL_SAME_TICKET = 50


class Venue:
    def __init__(self, client):
        self.owner, self.o_tok, self.org = owner_with_org(client)
        self.oid = self.org["id"]
        self.staff, self.s_tok = new_member(client, self.o_tok, self.oid, "staff")
        self.ev, (self.tt,) = sale_event(client, self.o_tok, self.oid, [
            {"name": "GA", "price_cents": PRICE, "fee_cents": FEE, "quantity": 1000, "max_per_order": 100},
        ], tax_rate_bps=BPS)
        self.eid = self.ev["id"]
        self.buyer, self.b_tok = register_user(client)

    def buy(self, client, n: int) -> tuple[str, list[dict]]:
        p = paid_order(client, self.b_tok, self.eid, lines((self.tt, n)))
        assert len(p["tickets"]) == n
        return p["order"]["id"], p["tickets"]

    def org_view(self, client, order_id: str) -> dict:
        """{ticket_id: ticket} as the org owner sees them (with current codes)."""
        r = get_order(client, self.o_tok, order_id)
        assert r.status_code == 200, r.text
        out = {}
        for t in r.json()["tickets"]:
            assert_ticket_shape(t, order_id=order_id)
            out[t["id"]] = t
        return out


def _moved(resp, original: dict, to: str) -> dict:
    """A winning transfer: 200 {ticket} with the new holder and count 1, and no code in the
    response (DECISIONS 147). Returns it with the new code read from the database."""
    t = assert_ticket_body(resp, code_hidden=True)
    t = {**t, "code": db_ticket_code(t["id"])}
    assert t["id"] == original["id"] and t["order_id"] == original["order_id"], t
    assert t["holder_email"] == to, (t, to)
    assert t["code"] != original["code"] and t["transfer_count"] == 1, t
    assert t["status"] == "valid", t
    return t


def _race_checkin(client, v: Venue) -> Counter:
    outcomes = Counter()
    for burst in range(BURSTS):
        order_id, tickets = v.buy(client, PAIRS_PER_BURST)
        recips = [unique_email("ra") for _ in tickets]
        calls = []
        for t, to in zip(tickets, recips):
            calls.append(lambda c, t=t, to=to: post_transfer(c, v.b_tok, t["id"], to))
            calls.append(lambda c, t=t: check_in(c, v.s_tok, v.oid, v.eid, t["code"]))
        results = fire_parallel(calls)
        assert_no_5xx(results, f"transfer vs check-in, burst {burst}")
        final = v.org_view(client, order_id)
        winners = []
        for i, (t, to) in enumerate(zip(tickets, recips)):
            tr, ci = results[2 * i], results[2 * i + 1]
            f = final[t["id"]]
            if ci.status_code == 200:
                assert_error(tr, 409, "ticket_checked_in")
                done = assert_ticket_body(ci)
                assert done["id"] == t["id"] and done["code"] == t["code"], done
                assert done["status"] == "checked_in" and done["holder_email"] == v.buyer["email"], done
                assert f["status"] == "checked_in" and f["holder_email"] == v.buyer["email"], f
                assert f["code"] == t["code"] and f["transfer_count"] == 0, f
                outcomes["check-in"] += 1
            else:
                assert_error(ci, 404, "not_found")
                moved = _moved(tr, t, to)
                assert f == moved, (f, moved)
                winners.append((t, moved["code"]))
                outcomes["transfer"] += 1
        # Where the transfer won, the old code stays dead and the new one checks in.
        for t, code in winners:
            assert_error(check_in(client, v.s_tok, v.oid, v.eid, t["code"]), 404, "not_found")
            r = check_in(client, v.s_tok, v.oid, v.eid, code)
            assert r.status_code == 200 and r.json()["ticket"]["id"] == t["id"], r.text
    return outcomes


def _race_refund(client, v: Venue) -> Counter:
    outcomes = Counter()
    for burst in range(BURSTS):
        order_id, tickets = v.buy(client, PAIRS_PER_BURST)
        recips = [unique_email("rb") for _ in tickets]
        calls = []
        for t, to in zip(tickets, recips):
            calls.append(lambda c, t=t, to=to: post_transfer(c, v.b_tok, t["id"], to))
            calls.append(lambda c, t=t: post_refund(c, v.o_tok, v.oid, order_id, [t["id"]]))
        results = fire_parallel(calls)
        assert_no_5xx(results, f"transfer vs refund, burst {burst}")
        final = v.org_view(client, order_id)
        for i, (t, to) in enumerate(zip(tickets, recips)):
            tr, rf = results[2 * i], results[2 * i + 1]
            assert rf.status_code == 201, f"refund must always win or follow: {rf.status_code} {rf.text}"
            assert_refund_shape(rf.json()["refund"], order_id=order_id, amount=PRICE + TAX, ticket_ids=[t["id"]])
            f = final[t["id"]]
            assert f["status"] == "void" and f["refunded_cents"] == PRICE + TAX, f
            if tr.status_code == 200:
                moved = _moved(tr, t, to)
                assert f["holder_email"] == to and f["transfer_count"] == 1, f
                assert f["code"] == moved["code"], (f, moved)
                outcomes["transfer then refund"] += 1
            else:
                assert_error(tr, 409, "ticket_void")
                assert f["holder_email"] == v.buyer["email"] and f["transfer_count"] == 0, f
                assert f["code"] == t["code"], f
                outcomes["refund first"] += 1
        # Every ticket of the order is void: the order is refunded, one refund entry per ticket.
        r = get_order(client, v.o_tok, order_id)
        assert r.json()["order"]["status"] == "refunded", r.text
        rows = ledger_rows(order_id)
        assert rows.count(("payment", PAIRS_PER_BURST * (PRICE + FEE + TAX))) == 1, rows
        assert sorted(a for typ, a in rows if typ == "refund") == [PRICE + TAX] * PAIRS_PER_BURST, rows
        assert len(rows) == 1 + PAIRS_PER_BURST, rows
    return outcomes


def _race_two_transfers(client, v: Venue) -> Counter:
    outcomes = Counter()
    for burst in range(BURSTS):
        order_id, tickets = v.buy(client, PAIRS_PER_BURST)
        pairs = [(unique_email("c1"), unique_email("c2")) for _ in tickets]
        calls = []
        for t, (to1, to2) in zip(tickets, pairs):
            calls.append(lambda c, t=t, to=to1: post_transfer(c, v.b_tok, t["id"], to))
            calls.append(lambda c, t=t, to=to2: post_transfer(c, v.b_tok, t["id"], to))
        results = fire_parallel(calls)
        assert_no_5xx(results, f"transfer vs transfer, burst {burst}")
        final = v.org_view(client, order_id)
        for i, (t, (to1, to2)) in enumerate(zip(tickets, pairs)):
            r1, r2 = results[2 * i], results[2 * i + 1]
            codes = sorted([r1.status_code, r2.status_code])
            assert codes == [200, 404], (codes, r1.text, r2.text)
            win, lose, to = (r1, r2, to1) if r1.status_code == 200 else (r2, r1, to2)
            assert_error(lose, 404, "not_found")
            moved = _moved(win, t, to)
            f = final[t["id"]]
            assert f == moved, (f, moved)
            outcomes["first" if win is r1 else "second"] += 1
    return outcomes


def _parallel_same_ticket(client, v: Venue) -> None:
    order_id, (t,) = v.buy(client, 1)
    recips = [unique_email("h") for _ in range(PARALLEL_SAME_TICKET)]
    results = fire_parallel([lambda c, to=to: post_transfer(c, v.b_tok, t["id"], to) for to in recips])
    assert_no_5xx(results, "parallel transfers of one ticket")
    ok = [i for i, r in enumerate(results) if r.status_code == 200]
    assert len(ok) == 1, Counter(r.status_code for r in results)
    for i, r in enumerate(results):
        if i != ok[0]:
            assert_error(r, 404, "not_found")
    winner = recips[ok[0]]
    moved = _moved(results[ok[0]], t, winner)
    assert v.org_view(client, order_id)[t["id"]] == moved
    # Exactly one code works at the door: the winner's.
    assert_error(check_in(client, v.s_tok, v.oid, v.eid, t["code"]), 404, "not_found")
    r = check_in(client, v.s_tok, v.oid, v.eid, moved["code"])
    assert r.status_code == 200 and r.json()["ticket"]["holder_email"] == winner, r.text


def test_transfer_races(client):
    v = Venue(client)
    rounds = BURSTS * PAIRS_PER_BURST

    a = _race_checkin(client, v)
    assert sum(a.values()) == rounds, a

    b = _race_refund(client, v)
    assert sum(b.values()) == rounds, b

    c = _race_two_transfers(client, v)
    assert sum(c.values()) == rounds, c

    _parallel_same_ticket(client, v)

    assert reconcile_rows() == []
