"""User-requested opt-in OpenAPI contract; feature contract comes from SPEC/A/B.

Set GATEHOUSE_DOCS_ENABLED=1 or 0 to match the target's ENABLE_DOCS setting.
The lifecycle test is disruptive and additionally requires GATEHOUSE_DOCKER_TESTS=1.
"""

import os
import re

import pytest

from conftest import assert_error, assert_json, new_client
from contract.test_runtime import _clean_env, _recreate_app, _running_config


EXPECTED = {
    "/api/health": "get",
    "/api/auth/register": "post",
    "/api/auth/login": "post",
    "/api/auth/logout": "post",
    "/api/me": "get",
    "/api/orgs": "get post",
    "/api/orgs/{org}": "get",
    "/api/orgs/{org}/members": "get post",
    "/api/orgs/{org}/members/{user}": "patch delete",
    "/api/orgs/{org}/teams": "get post",
    "/api/orgs/{org}/teams/{team}": "patch delete",
    "/api/orgs/{org}/teams/{team}/members": "get post",
    "/api/orgs/{org}/teams/{team}/members/{user}": "delete",
    "/api/orgs/{org}/events": "get post",
    "/api/orgs/{org}/events/{event}": "get patch",
    "/api/orgs/{org}/events/{event}/publish": "post",
    "/api/orgs/{org}/events/{event}/cancel": "post",
    "/api/orgs/{org}/events/{event}/ticket-types": "post",
    "/api/orgs/{org}/events/{event}/ticket-types/{tt}": "patch",
    "/api/events": "get",
    "/api/events/{event}": "get",
    "/api/events/{event}/ticket-types/{tt}/seats": "get",
    "/api/orgs/{org}/events/{event}/promo-codes": "get post",
    "/api/orgs/{org}/events/{event}/promo-codes/{promo}": "patch",
    "/api/events/{event}/orders": "post",
    "/api/orders/{order}": "get",
    "/api/orders/{order}/pay": "post",
    "/api/orders/{order}/cancel": "post",
    "/api/me/orders": "get",
    "/api/me/tickets": "get",
    "/api/orgs/{org}/orders": "get",
    "/api/tickets/{ticket}": "get",
    "/api/tickets/{ticket}/transfer": "post",
    "/api/events/{event}/ticket-types/{tt}/waitlist": "post delete",
    "/api/events/{event}/ticket-types/{tt}/waitlist/me": "get",
    "/api/orgs/{org}/orders/{order}/refunds": "post",
    "/api/orgs/{org}/ledger": "get",
    "/api/orgs/{org}/events/{event}/check-in": "post",
    "/api/orgs/{org}/events/{event}/attendees": "get",
    "/api/orgs/{org}/events/{event}/attendees/import": "post",
    "/api/orgs/{org}/events/{event}/attendees.csv": "get",
    "/api/orgs/{org}/events/{event}/cover": "put",
    "/api/events/{event}/cover": "get",
    "/api/orgs/{org}/webhooks": "get post",
    "/api/orgs/{org}/webhooks/{webhook}": "delete",
    "/api/orgs/{org}/webhooks/{webhook}/deliveries": "get",
}

JSON_FIELDS = {
    ("post", "/api/auth/register"): {"email", "password", "name"},
    ("post", "/api/auth/login"): {"email", "password"},
    ("post", "/api/orgs"): {"name", "slug"},
    ("post", "/api/orgs/{org}/members"): {"email", "role"},
    ("patch", "/api/orgs/{org}/members/{user}"): {"role"},
    ("post", "/api/orgs/{org}/teams"): {"name", "parent_team_id"},
    ("patch", "/api/orgs/{org}/teams/{team}"): {"name", "parent_team_id"},
    ("post", "/api/orgs/{org}/teams/{team}/members"): {"user_id", "role"},
    ("post", "/api/orgs/{org}/events"): {
        "title", "description", "timezone", "starts_at_local", "ends_at_local", "team_id", "tax_rate_bps",
    },
    ("patch", "/api/orgs/{org}/events/{event}"): {
        "title", "description", "timezone", "starts_at_local", "ends_at_local", "team_id", "tax_rate_bps",
    },
    ("post", "/api/orgs/{org}/events/{event}/ticket-types"): {
        "name", "price_cents", "quantity", "max_per_order", "sales_start", "sales_end", "fee_cents", "seats",
    },
    ("patch", "/api/orgs/{org}/events/{event}/ticket-types/{tt}"): {
        "name", "price_cents", "quantity", "max_per_order", "sales_start", "sales_end", "fee_cents",
    },
    ("post", "/api/orgs/{org}/events/{event}/promo-codes"): {
        "code", "discount_type", "discount_value", "max_redemptions", "ticket_type_ids",
        "starts_at", "ends_at", "active",
    },
    ("patch", "/api/orgs/{org}/events/{event}/promo-codes/{promo}"): {
        "max_redemptions", "ends_at", "active",
    },
    ("post", "/api/events/{event}/orders"): {"items", "promo_code"},
    ("post", "/api/orders/{order}/pay"): {"card_number"},
    ("post", "/api/tickets/{ticket}/transfer"): {"to_email"},
    ("post", "/api/orgs/{org}/orders/{order}/refunds"): {"ticket_ids"},
    ("post", "/api/orgs/{org}/events/{event}/check-in"): {"code"},
    ("post", "/api/orgs/{org}/webhooks"): {"url", "events"},
}
PAGINATED = {
    path for path in EXPECTED if path.endswith((
        "/orgs", "/members", "/teams", "/events", "/promo-codes", "/orders",
        "/tickets", "/seats", "/attendees", "/ledger", "/webhooks", "/deliveries",
    ))
}


def _normalized(path):
    return re.sub(r"\{[^}]+\}", "{}", path)


def _resolve(document, node):
    seen = set()
    while "$ref" in node:
        reference = node["$ref"]
        assert reference.startswith("#/") and reference not in seen
        seen.add(reference)
        node = document
        for component in reference[2:].split("/"):
            node = node[component.replace("~1", "/").replace("~0", "~")]
    return node


def _enabled_contract(client):
    primary = client.get("/openapi.json")
    assert primary.status_code == 200
    assert_json(primary)
    document = primary.json()
    alias = client.get("/api/openapi.json")
    assert alias.status_code == 200
    assert_json(alias)
    assert alias.json() == document
    assert document["openapi"].startswith("3.")
    operations = {
        (method, _normalized(path)): (path, operation, item)
        for path, item in document["paths"].items()
        for method, operation in item.items()
        if method in {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
    }
    expected = {(method, _normalized(path)) for path, methods in EXPECTED.items()
                for method in methods.split()}
    assert len(expected) == 57
    assert set(operations) == expected
    operation_ids = []
    optional_idempotency_headers = []
    for (method, normalized), (path, operation, item) in operations.items():
        operation_ids.append(operation["operationId"])
        assert operation["responses"], (method, path)
        parameters = [_resolve(document, parameter)
                      for parameter in item.get("parameters", []) + operation.get("parameters", [])]
        path_names = set(re.findall(r"\{([^}]+)\}", path))
        declared = {parameter["name"] for parameter in parameters if parameter["in"] == "path"}
        assert declared == path_names
        assert all(parameter.get("required") is True
                   for parameter in parameters if parameter["in"] == "path")
        for source_path in PAGINATED:
            if method == "get" and normalized == _normalized(source_path):
                queries = {parameter["name"] for parameter in parameters if parameter["in"] == "query"}
                assert {"limit", "cursor"} <= queries, (method, path)
        for (body_method, source_path), fields in JSON_FIELDS.items():
            if method == body_method and normalized == _normalized(source_path):
                body = _resolve(document, operation["requestBody"])
                schema = _resolve(document, body["content"]["application/json"]["schema"])
                assert fields <= set(schema["properties"]), (method, path)
        if method == "post" and (normalized == _normalized("/api/events/{event}/orders")
                                or normalized.endswith("/refunds")):
            required_header = any(parameter["in"] == "header"
                                  and parameter["name"].lower() == "idempotency-key"
                                  and parameter.get("required") is True for parameter in parameters)
            if not required_header:
                optional_idempotency_headers.append(f"{method.upper()} {path}")
        if path.endswith("/attendees/import") or (method == "put" and path.endswith("/cover")):
            body = _resolve(document, operation["requestBody"])
            schema = _resolve(document, body["content"]["multipart/form-data"]["schema"])
            assert schema["properties"]["file"]["format"] == "binary"
    assert len(set(operation_ids)) == 57
    event_list = operations[("get", "/api/events")][1]
    assert any(parameter["in"] == "query" and parameter["name"] == "org"
               for parameter in event_list["parameters"])
    attendees = operations[("get", _normalized("/api/orgs/{org}/events/{event}/attendees"))][1]
    assert any(parameter["in"] == "query" and parameter["name"] == "q"
               for parameter in attendees["parameters"])
    assert not optional_idempotency_headers, (
        "SPEC requires Idempotency-Key; schema must mark the header required: "
        + ", ".join(optional_idempotency_headers)
    )
    # Documentation must not change the normal router's errors or auth precedence.
    assert_error(client.get("/api/unknown-schema-regression"), 404, "not_found")
    assert_error(client.get("/api/me"), 401, "unauthenticated")


def _disabled_contract(client):
    for path in ("/openapi.json", "/api/openapi.json", "/docs", "/redoc"):
        assert_error(client.get(path), 404, "not_found")
    assert_error(client.get("/api/me"), 401, "unauthenticated")


@pytest.mark.skipif(os.environ.get("GATEHOUSE_DOCS_ENABLED") != "1",
                    reason="requires ENABLE_DOCS=1 on the target server")
def test_docs_schema_all_57_operations_and_inputs(client):
    _enabled_contract(client)


@pytest.mark.skipif(os.environ.get("GATEHOUSE_DOCS_ENABLED") != "0",
                    reason="set GATEHOUSE_DOCS_ENABLED=0 for an ENABLE_DOCS=0 target server")
def test_docs_disabled_preserves_error_envelope(client):
    _disabled_contract(client)


@pytest.mark.docker
def test_docs_schema_opt_in_lifecycle():
    snapshot = _running_config()
    try:
        _recreate_app(_clean_env(**{**snapshot, "ENABLE_DOCS": "1"}), "docs enabled")
        with new_client() as client:
            _enabled_contract(client)
        _recreate_app(_clean_env(**{**snapshot, "ENABLE_DOCS": "0"}), "docs disabled")
        with new_client() as client:
            _disabled_contract(client)
    finally:
        _recreate_app(_clean_env(**snapshot), "docs configuration restored")
    assert _running_config() == snapshot
