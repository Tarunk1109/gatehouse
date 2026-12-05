"""Regressions for the final review findings (harness/review-findings.md, master e0409bf).

Each test reproduces one finding from its spec rule; the app was fixed, not the test.
"""

from __future__ import annotations

import csv
import io

from conftest import (
    DEFAULT_EVENT,
    FUTURE_EVENT,
    assert_error,
    auth,
    create_event,
    create_promo,
    create_ticket_type,
    lines,
    new_code,
    owner_with_org,
    post_order,
    post_promo,
    post_promo_order,
    random_id,
    reconcile_rows,
    register_user,
    sale_event,
)


# SPEC 404 > 403 > 400; Addendum A: an unknown team_id is 404 (DECISIONS 86).
def test_event_unknown_team_404_before_semantic_400(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    body = {**DEFAULT_EVENT, **FUTURE_EVENT, "timezone": "Invalid/Zone", "team_id": random_id()}
    assert_error(client.post(f"/api/orgs/{oid}/events", json=body, headers=auth(tok)), 404, "not_found")
    for bad in ({"ends_at_local": "2030-06-01T18:00"}, {"starts_at_local": "2030-13-01T10:00"}):
        body = {**DEFAULT_EVENT, **FUTURE_EVENT, **bad, "team_id": random_id()}
        assert_error(client.post(f"/api/orgs/{oid}/events", json=body, headers=auth(tok)), 404, "not_found")
    # A malformed body shape can't be evaluated: still 400 first.
    body = {**DEFAULT_EVENT, **FUTURE_EVENT, "title": 5, "team_id": random_id()}
    assert_error(client.post(f"/api/orgs/{oid}/events", json=body, headers=auth(tok)), 400, "validation_error")

    ev = create_event(client, tok, oid, **FUTURE_EVENT)
    url = f"/api/orgs/{oid}/events/{ev['id']}"
    r = client.patch(url, json={"timezone": "Invalid/Zone", "team_id": random_id()}, headers=auth(tok))
    assert_error(r, 404, "not_found")
    r = client.patch(url, json={"description": 5, "team_id": random_id()}, headers=auth(tok))
    assert_error(r, 400, "validation_error")
    # Without a team the semantic 400 is unchanged.
    assert_error(client.patch(url, json={"timezone": "Invalid/Zone"}, headers=auth(tok)), 400, "validation_error")


# Output timestamps are YYYY-MM-DDTHH:MM:SSZ: a four-digit year, even below 1000.
def test_timestamps_keep_four_digit_year(client):
    _, tok, org = owner_with_org(client)
    ev = create_event(client, tok, org["id"], timezone="UTC",
                      starts_at_local="0999-01-01T10:00", ends_at_local="0999-01-01T11:00")
    assert ev["starts_at"] == "0999-01-01T10:00:00Z", ev
    assert ev["ends_at"] == "0999-01-01T11:00:00Z", ev


# A row-level problem in an import fails that row only (P4 import contract).
def test_import_long_field_fails_only_its_row(client):
    _, tok, org = owner_with_org(client)
    ev = create_event(client, tok, org["id"], **FUTURE_EVENT)
    tt = create_ticket_type(client, tok, org["id"], ev["id"], name="GA", quantity=10)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["email", "name", "ticket_type"])
    w.writerow(["ok@example.com", "Fine", tt["name"]])
    w.writerow(["long@example.com", "N" * 131_073, tt["name"]])
    data = out.getvalue().encode()
    assert len(data) < 1_048_576
    r = client.post(f"/api/orgs/{org['id']}/events/{ev['id']}/attendees/import", headers=auth(tok),
                    files={"file": ("a.csv", data, "text/csv")})
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1, r.json()
    assert [e["row"] for e in r.json()["errors"]] == [2], r.json()


# Addendum B: ticket_type_ids is a list of this event's types, with no count cap.
def test_promo_accepts_more_than_100_ticket_types(client):
    _, tok, org = owner_with_org(client)
    ev = create_event(client, tok, org["id"], **FUTURE_EVENT)
    ids = [create_ticket_type(client, tok, org["id"], ev["id"], name=f"T{i}", quantity=1)["id"]
           for i in range(101)]
    p = create_promo(client, tok, org["id"], ev["id"], discount_type="percent", discount_value=10,
                     ticket_type_ids=ids)
    assert sorted(p["ticket_type_ids"]) == sorted(ids)
    # Membership is still validated.
    r = post_promo(client, tok, org["id"], ev["id"],
                   body={"code": new_code(), "discount_type": "percent", "discount_value": 10,
                         "ticket_type_ids": ids + [random_id()]})
    assert_error(r, 400, "validation_error")


# Addendum B: amount is at least 1 cent (clamped to the price at order time); max_redemptions
# is any positive integer.
def test_promo_large_amount_and_max_redemptions(client):
    _, tok, org = owner_with_org(client)
    ev, (tt,) = sale_event(client, tok, org["id"], [{"price_cents": 2500, "quantity": 5}])
    big = create_promo(client, tok, org["id"], ev["id"], code=new_code("BIG1"),
                       discount_type="amount", discount_value=100_000_001)
    assert big["discount_value"] == 100_000_001
    many = create_promo(client, tok, org["id"], ev["id"], code=new_code("BIG2"),
                        discount_type="percent", discount_value=10, max_redemptions=1_000_000_001)
    assert many["max_redemptions"] == 1_000_000_001
    r = client.patch(f"/api/orgs/{org['id']}/events/{ev['id']}/promo-codes/{many['id']}",
                     json={"max_redemptions": 5_000_000_000}, headers=auth(tok))
    assert r.status_code == 200 and r.json()["promo_code"]["max_redemptions"] == 5_000_000_000, r.text
    # The amount discount is clamped to the ticket price.
    _, buyer = register_user(client)
    r = post_promo_order(client, buyer, ev["id"], lines((tt, 1)), code=big["code"])
    assert r.status_code == 201, r.text
    assert r.json()["order"]["discount_cents"] == 2500
    assert r.json()["order"]["total_cents"] == 0
    assert reconcile_rows() == []


# Addendum B: an unknown code is 400 invalid_promo_code, whatever its length within the body cap.
def test_long_promo_code_is_invalid_promo_code(client):
    _, tok, org = owner_with_org(client)
    ev, (tt,) = sale_event(client, tok, org["id"])
    _, buyer = register_user(client)
    for code in ("Q" * 201, "Q" * 50_000):
        assert_error(post_promo_order(client, buyer, ev["id"], lines((tt, 1)), code=code),
                     400, "invalid_promo_code")


# reconcile.sql must stay usable for any valid order: 22 units at the 100,000,000-cent maximum
# total 2,200,000,000 cents, past 32-bit integer range.
def test_reconcile_handles_high_value_order(client):
    _, tok, org = owner_with_org(client)
    ev, (tt,) = sale_event(client, tok, org["id"],
                           [{"price_cents": 100_000_000, "quantity": 22, "max_per_order": 22}])
    _, buyer = register_user(client)
    r = post_order(client, buyer, ev["id"], lines((tt, 22)))
    assert r.status_code == 201, r.text
    assert r.json()["order"]["total_cents"] == 2_200_000_000
    assert reconcile_rows() == []
