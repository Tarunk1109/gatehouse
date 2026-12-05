"""Pagination for the P3 list: R9 for GET /api/orgs/{orgId}/ledger.

The ledger page is `{items, next_cursor, summary}`; `summary` covers every entry
the caller may see, whatever the page or cursor (spec, DECISIONS 76).

Note (R9): "oldest first" is read as the order the entries were written. 101
entries are made one by one, payments and refunds interleaved, so the expected
order is known. Entries are keyed by (type, order_id, refund_id), which is unique.
Note (R9): a non-integer limit is 400, as for the other lists.
"""

from __future__ import annotations

from conftest import (
    assert_error,
    assert_ledger_page,
    get_ledger,
    lines,
    new_member,
    owner_with_org,
    paid_order,
    refund_tickets,
    register_user,
    sale_event,
    summary_of,
    walk_ledger,
)

N_ITEMS = 101


def _key(e):
    return (e["type"], e["order_id"], e["refund_id"])


def test_pagination_contract_ledger(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, tok, oid, "staff")
    ev, (a,) = sale_event(client, tok, oid, [{"price_cents": 150, "quantity": 1000}])
    ev2, (b,) = sale_event(client, tok, oid, [{"price_cents": 275, "quantity": 1000}])
    _, b_tok = register_user(client)
    # Another org's entries never appear.
    _, x_tok, org_x = owner_with_org(client)
    ev_x, (tx,) = sale_event(client, x_tok, org_x["id"], [{"price_cents": 999, "quantity": 100}])

    expected = []
    paid = []
    for i in range(61):
        ev_i, tt = (ev, a) if i % 2 == 0 else (ev2, b)
        p = paid_order(client, b_tok, ev_i["id"], lines((tt, 2)))
        paid.append(p)
        expected.append(("payment", p["order"]["id"], None))
        if 1 <= i <= 40:
            prev = paid[i - 1]
            rf = refund_tickets(client, tok, oid, prev["order"]["id"], prev["tickets"][:1])["refund"]
            expected.append(("refund", prev["order"]["id"], rf["id"]))
        if i == 30:
            paid_order(client, b_tok, ev_x["id"], lines((tx, 1)))
    assert len(expected) == N_ITEMS

    def get(**params):
        return get_ledger(client, tok, oid, **params)

    full = [e for p in walk_ledger(client, tok, oid, limit=100) for e in p["items"]]
    assert [_key(e) for e in full] == expected
    want_summary = summary_of(full)
    assert want_summary["gross_cents"] == sum(p["order"]["total_cents"] for p in paid)
    assert want_summary["refunded_cents"] == sum(paid[i]["tickets"][0]["price_cents"] for i in range(40))

    def keys(body):
        return [_key(e) for e in body["items"]]

    # Default limit is 50, oldest first, summary over the whole org.
    first = assert_ledger_page(get())
    assert len(first["items"]) == 50
    assert keys(first) == expected[:50]
    assert isinstance(first["next_cursor"], str)
    assert first["summary"] == want_summary
    second = assert_ledger_page(get(cursor=first["next_cursor"]))
    assert keys(second) == expected[50:100]
    assert second["summary"] == want_summary
    third = assert_ledger_page(get(cursor=second["next_cursor"]))
    assert keys(third) == expected[100:]
    assert third["next_cursor"] is None
    assert third["summary"] == want_summary

    # limit=100 and anything above it gives 100.
    for limit in (100, 101, 1000, 10**9):
        page = assert_ledger_page(get(limit=limit))
        assert keys(page) == expected[:100], (limit, len(page["items"]))
        assert isinstance(page["next_cursor"], str) and page["summary"] == want_summary
        last = assert_ledger_page(get(limit=limit, cursor=page["next_cursor"]))
        assert keys(last) == expected[100:] and last["next_cursor"] is None
        assert last["summary"] == want_summary

    # limit=1 and the exact fit.
    one = assert_ledger_page(get(limit=1))
    assert keys(one) == expected[:1] and one["next_cursor"] and one["summary"] == want_summary
    pages = walk_ledger(client, tok, oid, limit=N_ITEMS)
    assert [len(p["items"]) for p in pages] == [100, 1]

    # An odd page size returns everything once, oldest first, with the same summary on every page.
    pages = walk_ledger(client, tok, oid, limit=7)
    walked = [_key(e) for p in pages for e in p["items"]]
    assert walked == expected
    assert len(set(walked)) == len(walked)
    assert all(len(p["items"]) == 7 for p in pages[:-1])
    assert pages[-1]["next_cursor"] is None and all(p["next_cursor"] for p in pages[:-1])
    assert all(p["summary"] == want_summary for p in pages)
    # Cursors are reusable and mix with another limit.
    again = assert_ledger_page(get(cursor=pages[0]["next_cursor"], limit=3))
    assert keys(again) == expected[7:10] and again["summary"] == want_summary

    # Bad limits and cursors the server never issued: 400.
    for bad in ("0", "-1", "-100", "abc", "1.5", "1e2", "0x10", "10abc"):
        assert_error(get(limit=bad), 400, "validation_error")
    assert_error(get(limit="0", cursor=first["next_cursor"]), 400, "validation_error")
    for bad in ("garbage!", "not-a-cursor", "%%%", "eyJmb28iOiJiYXIifQ", "AAAA", "x" * 2000, "' OR 1=1 --"):
        assert_error(get(cursor=bad), 400, "validation_error")
        assert_error(get(cursor=bad, limit=5), 400, "validation_error")
    # Staff: 403 whatever the params.
    assert_error(get_ledger(client, s_tok, oid, limit=0), 403, "forbidden")
    assert_error(get_ledger(client, s_tok, oid, cursor=first["next_cursor"]), 403, "forbidden")


def test_pagination_small_lists_ledger(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    zero = {"gross_cents": 0, "refunded_cents": 0, "net_cents": 0, "fees_cents": 0, "tax_cents": 0}
    for limit in (None, 1, 100, 1000):
        params = {} if limit is None else {"limit": limit}
        assert assert_ledger_page(get_ledger(client, tok, oid, **params)) == \
            {"items": [], "next_cursor": None, "summary": zero}

    ev, (tt,) = sale_event(client, tok, oid, [{"price_cents": 1234, "quantity": 10}])
    _, b_tok = register_user(client)
    p = paid_order(client, b_tok, ev["id"], lines((tt, 1)))
    for limit in (None, 1, 2, 100):
        params = {} if limit is None else {"limit": limit}
        body = assert_ledger_page(get_ledger(client, tok, oid, **params))
        assert [(e["type"], e["order_id"], e["amount_cents"]) for e in body["items"]] == \
            [("payment", p["order"]["id"], 1234)]
        assert body["next_cursor"] is None
        assert body["summary"] == {"gross_cents": 1234, "refunded_cents": 0, "net_cents": 1234,
                                   "fees_cents": 0, "tax_cents": 0}
    assert_error(get_ledger(client, tok, oid, limit=0), 400, "validation_error")
    assert_error(get_ledger(client, tok, oid, cursor="bogus"), 400, "validation_error")
