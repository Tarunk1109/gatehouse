"""Pagination for the PB2 list: R9 for GET /api/orgs/{orgId}/events/{eventId}/promo-codes.

Reuses the shared contract from test_pagination.py (default 50, clamp at 100, bad
limit or cursor 400, oldest first, cursors reusable).

Note (R9): "oldest first" is read as creation order. 101 codes are created one by one;
their codes are chosen so that sorting by code would give a different order.
Codes of another event (same org) and of another org never appear.
"""

from __future__ import annotations

from contract.test_pagination import N_ITEMS, _assert_pagination_contract, _check_formats

from conftest import (
    assert_error,
    assert_page,
    auth,
    cancel_event,
    create_promo,
    new_member,
    owner_with_org,
    promo_url,
    sale_event,
    walk_pages,
)


def test_pagination_contract_promo_codes(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, tok, oid, "staff")
    ev, (tt,) = sale_event(client, tok, oid, [{"name": "GA"}])
    other, _ = sale_event(client, tok, oid, [{"name": "Other"}])
    _, x_tok, org_x = owner_with_org(client)
    ev_x, _ = sale_event(client, x_tok, org_x["id"])

    expected = []
    for i in range(N_ITEMS):
        # Descending codes: creation order differs from code order.
        p = create_promo(client, tok, oid, ev["id"], code=f"PG-{999 - i:03d}",
                         discount_type="amount" if i % 2 else "percent", discount_value=1 + i % 50,
                         ticket_type_ids=[tt["id"]] if i % 3 == 0 else [])
        expected.append(p["id"])
        if i in (10, 60):
            create_promo(client, tok, oid, other["id"], code=f"PG-{999 - i:03d}")
            create_promo(client, x_tok, org_x["id"], ev_x["id"], code=f"PG-{999 - i:03d}")
    assert len(set(expected)) == N_ITEMS

    path = promo_url(oid, ev["id"])
    _assert_pagination_contract(client, "promo codes", path, auth(tok), {}, expected, lambda i: i["id"])
    # Staff walk the same list.
    walked = [p for page in walk_pages(client, path, headers=auth(s_tok), limit=33) for p in page["items"]]
    assert [p["id"] for p in walked] == expected
    assert [p["code"] for p in walked] == [f"PG-{999 - i:03d}" for i in range(N_ITEMS)]
    # A cancelled event's codes can still be listed and paged.
    assert cancel_event(client, tok, oid, ev["id"]).status_code == 200
    first = assert_page(client.get(path, headers=auth(tok)))
    assert [p["id"] for p in first["items"]] == expected[:50]
    _check_formats(first, "promo codes")


def test_pagination_small_lists_promo_codes(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, tok, oid, "staff")
    ev, _ = sale_event(client, tok, oid)
    path = promo_url(oid, ev["id"])
    for t in (tok, s_tok):
        for limit in (None, 1, 100, 1000):
            q = {} if limit is None else {"limit": limit}
            assert assert_page(client.get(path, params=q, headers=auth(t))) == {"items": [], "next_cursor": None}

    p = create_promo(client, tok, oid, ev["id"], code="only-one", max_redemptions=3)
    for limit in (None, 1, 2, 100):
        q = {} if limit is None else {"limit": limit}
        body = assert_page(client.get(path, params=q, headers=auth(s_tok)))
        assert body == {"items": [p], "next_cursor": None}
        _check_formats(body, "promo codes")
    for bad in ({"limit": 0}, {"limit": "abc"}, {"cursor": "bogus"}):
        assert_error(client.get(path, params=bad, headers=auth(tok)), 400, "validation_error")
