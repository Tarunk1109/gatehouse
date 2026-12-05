"""ST9: overlapping seat requests serialize without double sale or server errors."""
import pytest

from conftest import (
    assert_error, assert_no_5xx, fire_parallel, pay_order, post_order,
    public_remaining, reconcile_rows, register_many,
)
from seat_helpers import seat_line, seat_map, venue


@pytest.mark.parametrize("price", [0, 1000])
def test_seat_overlap_race(client, price):
    # Independent pairs ask for overlapping two-seat sets in opposite order. There
    # must be one winner per pair, even when every pair competes simultaneously.
    pairs = 25
    labels = [f"P{i}-{j}" for i in range(pairs) for j in range(3)]
    _, _, eid, tt = venue(client, labels, price_cents=price, max_per_order=100)
    users = register_many(4)
    calls = []
    for i in range(pairs):
        tok_a, tok_b = users[i % 4][1], users[(i + 1) % 4][1]
        a, b, c = [f"P{i}-{j}" for j in range(3)]
        calls.append(lambda c_, tok=tok_a, a=a, b=b:
                     post_order(c_, tok, eid, [seat_line(tt, a, b)]))
        calls.append(lambda c_, tok=tok_b, b=b, c=c:
                     post_order(c_, tok, eid, [seat_line(tt, c, b)]))
    results = fire_parallel(calls)
    assert_no_5xx(results, "overlapping seat order race (timeouts are failures)")
    winners, claimed = [], set()
    for i in range(pairs):
        rs = results[2*i:2*i+2]
        assert sorted(r.status_code for r in rs) == [201, 409], [(r.status_code, r.text) for r in rs]
        for j, r in enumerate(rs):
            if r.status_code == 409:
                assert_error(r, 409, "seat_unavailable")
                continue
            body = r.json()
            seats = body["order"]["items"][0]["seats"]
            assert len(seats) == 2 and claimed.isdisjoint(seats), body
            claimed.update(seats)
            tok = users[(i + j) % 4][1]
            winners.append((tok, body))
    assert len(claimed) == 2 * pairs
    assert public_remaining(client, eid)[tt["id"]] == pairs
    states = seat_map(client, eid, tt["id"])
    assert {s["label"] for s in states if s["status"] != "available"} == claimed
    live = []
    if price:
        paid = fire_parallel([lambda c, tok=tok, b=b: pay_order(c, tok, b["order"]["id"])
                              for tok, b in winners])
        assert_no_5xx(paid, "pay winners of overlapping seat race")
        for r in paid:
            assert r.status_code == 200, r.text
            live.extend(r.json()["tickets"])
    else:
        for _, b in winners:
            assert b["order"]["status"] == "paid"
            live.extend(b["tickets"])
    assert len(live) == len({t["seat"] for t in live}) == 2 * pairs
    assert {t["seat"] for t in live} == claimed
    assert all(s["status"] == "sold" for s in seat_map(client, eid, tt["id"])
               if s["label"] in claimed)
    assert reconcile_rows() == []


def test_seat_same_claim_many_callers(client):
    _, _, eid, tt = venue(client, ["Only"], price_cents=1000)
    users = register_many(4)
    results = fire_parallel([lambda c, tok=users[i % 4][1]:
                             post_order(c, tok, eid, [seat_line(tt, "ONLY")]) for i in range(50)])
    assert_no_5xx(results, "50 callers claim one seat")
    assert sum(r.status_code == 201 for r in results) == 1
    for r in results:
        if r.status_code != 201:
            assert_error(r, 409, "seat_unavailable")
    assert seat_map(client, eid, tt["id"]) == [{"label": "Only", "status": "held"}]
    assert reconcile_rows() == []
