"""P5 R10/N2/D18: malformed authenticated input and secret handling.

Malformed fields follow PLAN 4.1/4.9: strict types, forbidden unknown fields,
NUL/lone-surrogate rejection, and a 1 MiB JSON cap. No application imports.
"""

from datetime import datetime, timezone
import json
import secrets

from conftest import (
    GOOD_CARD, assert_error, assert_order_shape, assert_page, auth, create_order,
    create_org, docker_compose, get_order, idem_key, lines, owner_with_org,
    pay_order, psql, register_user, sale_event, sql_literal,
)
from contract.test_p4_webhooks import add_hook, attempts, receiver, wait_until


def _absent(haystack, values, label):
    # Do not let pytest's assertion rewriting print the secret on a failure.
    leaked = any(value in haystack for value in values)
    assert not leaked, label


def _since():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _app_logs(since):
    return docker_compose("logs", "--no-color", "--since", since, "app")


def test_fuzz_no_500(client):
    """R10: every malformed case reaches validation on an existing authorized resource."""
    _, token, org = owner_with_org(client)
    event, (tt,) = sale_event(client, token, org["id"], [{"price_cents": 2500}])
    order = create_order(client, token, event["id"], lines((tt, 1)))["order"]
    event_path = f"/api/orgs/{org['id']}/events/{event['id']}"
    routes = [
        ("PATCH", event_path),
        ("PATCH", f"{event_path}/ticket-types/{tt['id']}"),
        ("POST", f"/api/events/{event['id']}/orders"),
        ("POST", f"/api/orders/{order['id']}/pay"),
        ("POST", f"/api/orgs/{org['id']}/webhooks"),
    ]
    malformed = [b"", b"{", b'{"a":', b'{"a":1,}', b"\xff",
                 b'{"title":"literal\x00nul"}']
    wrong_roots = [None, True, False, 42, 3.14, "text", [], ["x"]]
    invalid_objects = [
        {"unknown_field": "x"}, {"unknown_field": "\x00"},
        {"unknown_field": "\ud800"}, {"unknown_field": "\udfff"},
    ]
    cases = malformed + [
        json.dumps(body, ensure_ascii=True).encode()
        for body in wrong_roots + invalid_objects
    ]
    for method, path in routes:
        for index, content in enumerate(cases):
            response = client.request(
                method, path, content=content,
                headers={**auth(token), "Content-Type": "application/json",
                         "Idempotency-Key": idem_key("fuzz")},
            )
            assert response.status_code == 400, (
                f"R10: {method} malformed case {index}: observed {response.status_code}"
            )
            assert_error(response, 400, "validation_error")
        response = client.request(
            method, path, content=b'{"unknown_field":"' + b"x" * 1_048_576 + b'"}',
            headers={**auth(token), "Content-Type": "application/json",
                     "Idempotency-Key": idem_key("oversize")},
        )
        assert_error(response, 413, "payload_too_large")

    field_cases = [
        ("PATCH", event_path, {"title": value})
        for value in (None, True, 123, [], {}, "\x00", "\ud800", "\udfff", "x" * 10001)
    ] + [
        ("PATCH", event_path, {field: value})
        for field in ("description", "timezone", "starts_at_local", "ends_at_local")
        for value in ("\x00", "\ud800", "\udfff")
    ] + [
        ("PATCH", f"{event_path}/ticket-types/{tt['id']}", {field: value})
        for field in ("price_cents", "quantity", "max_per_order", "fee_cents")
        for value in (None, True, "2", 1.5, [], {})
    ] + [
        ("POST", f"/api/events/{event['id']}/orders", {"items": value})
        for value in (None, True, "tickets", {}, [None], [{"ticket_type_id": tt["id"], "quantity": True}])
    ]
    for index, (method, path, body) in enumerate(field_cases):
        response = client.request(
            method, path, content=json.dumps(body, ensure_ascii=True).encode(),
            headers={**auth(token), "Content-Type": "application/json",
                     "Idempotency-Key": idem_key("fields")},
        )
        assert response.status_code == 400, f"R10: field case {index}: observed {response.status_code}"
        assert_error(response, 400, "validation_error")
    # Invalid requests did not pay the order, reserve more stock, or corrupt the event.
    current = get_order(client, token, order["id"])
    assert current.status_code == 200
    assert current.json()["order"]["status"] == "pending"
    detail = client.get(f"/api/events/{event['id']}")
    assert detail.status_code == 200
    assert detail.json()["ticket_types"][0]["remaining"] == tt["quantity"] - 1


def test_card_not_persisted(client):
    """D18: approved PAN is neither returned, stored in related rows, nor logged."""
    since = _since()
    _, token, org = owner_with_org(client)
    event, (tt,) = sale_event(client, token, org["id"], [{"price_cents": 2500}])
    order = create_order(client, token, event["id"], lines((tt, 2)))["order"]
    response = pay_order(client, token, order["id"])
    assert response.status_code == 200, f"D18: payment observed {response.status_code}"
    _absent(response.text, [GOOD_CARD], "D18: full PAN exposed in payment response")
    paid = response.json()["order"]
    assert_order_shape(paid, status="paid")
    assert paid["card_last4"] == GOOD_CARD[-4:]
    assert type(paid["total_cents"]) is int and paid["total_cents"] == 5000
    for path in (f"/api/orders/{order['id']}", "/api/me/orders",
                 f"/api/orgs/{org['id']}/orders", f"/api/orgs/{org['id']}/ledger"):
        result = client.get(path, headers=auth(token))
        assert result.status_code == 200
        _absent(result.text, [GOOD_CARD], "D18: full PAN exposed in a read response")

    # Read-only, indexed scope predicates: inspect every column (JSON/text included)
    # in the order and its line items, tickets, and ledger entries, not a global dump.
    oid = sql_literal(order["id"])
    pan = sql_literal(GOOD_CARD)
    result = psql(
        "SELECT count(*) FROM ("
        f" SELECT row_to_json(o)::text AS body FROM orders o WHERE id = {oid}"
        f" UNION ALL SELECT row_to_json(i)::text FROM order_items i WHERE order_id = {oid}"
        f" UNION ALL SELECT row_to_json(t)::text FROM tickets t WHERE order_id = {oid}"
        f" UNION ALL SELECT row_to_json(l)::text FROM ledger_entries l WHERE order_id = {oid}"
        f") related WHERE position({pan} IN body) > 0"
    )
    assert result.strip() == "0", "D18: full PAN persisted in payment-related records"
    _absent(_app_logs(since), [GOOD_CARD], "D18: full PAN appeared in application logs")


def test_no_secrets_in_logs(client, receiver):
    """N2: actual auth/payment/webhook traffic must not leak its credentials."""
    since = _since()
    password = secrets.token_urlsafe(36)
    user, token = register_user(client, password=password)
    org = create_org(client, token)
    base, records = receiver
    hook = add_hook(client, token, org["id"], base + "/p5-secrets", ["order.paid"])
    secret = hook["secret"]
    sensitive = [password, token, secret, GOOD_CARD]
    event, (tt,) = sale_event(client, token, org["id"], [{"price_cents": 2500}])
    order = create_order(client, token, event["id"], lines((tt, 1)))["order"]
    response = pay_order(client, token, order["id"])
    assert response.status_code == 200, f"N2: payment observed {response.status_code}"
    _absent(response.text, sensitive, "N2: credentials exposed in payment response")
    assert response.json()["order"]["card_last4"] == GOOD_CARD[-4:]
    for path in ("/api/me", f"/api/orgs/{org['id']}/webhooks",
                 f"/api/orders/{order['id']}", f"/api/events/{event['id']}"):
        result = client.get(path, headers=auth(token))
        assert result.status_code == 200
        _absent(result.text, sensitive, "N2: credentials exposed outside their issuance response")
    listed = assert_page(client.get(f"/api/orgs/{org['id']}/webhooks", headers=auth(token)))
    assert all("secret" not in item for item in listed["items"])
    # Exercise invalid-body logging as well as successful sensitive requests.
    rejected = client.post(
        f"/api/orders/{order['id']}/pay", headers=auth(token),
        json={"card_number": GOOD_CARD, "unexpected_password": password},
    )
    _absent(rejected.text, sensitive, "N2: credentials echoed in validation error")
    assert_error(rejected, 400, "validation_error")
    wait_until(lambda: attempts(client, token, org["id"], hook["webhook"]["id"]))
    wait_until(lambda: bool(records))
    for record in records:
        _absent(record["body"].decode(), sensitive, "N2: credentials exposed in webhook body")
    _absent(_app_logs(since), sensitive, "N2: credentials appeared in application logs")
    assert user["id"]  # Account is real, rather than fabricated auth-header input.
