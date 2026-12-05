"""Black-box helpers for Addendum B reserved seats."""
from conftest import auth, create_event, owner_with_org, publish, FUTURE_EVENT, walk_pages


def seated_type(client, token, org_id, event_id, labels=None, **fields):
    body = {"name": "Reserved", "price_cents": 1000,
            "seats": labels if labels is not None else ["A1", "a2", "BAL-3"], **fields}
    r = client.post(f"/api/orgs/{org_id}/events/{event_id}/ticket-types",
                    headers=auth(token), json=body)
    assert r.status_code == 201, r.text
    return r.json()["ticket_type"]


def venue(client, labels=None, **fields):
    _, token, org = owner_with_org(client)
    event = create_event(client, token, org["id"], **FUTURE_EVENT)
    tt = seated_type(client, token, org["id"], event["id"], labels, **fields)
    publish(client, token, org["id"], event["id"])
    return token, org["id"], event["id"], tt


def seat_line(tt, *labels):
    return {"ticket_type_id": tt["id"] if isinstance(tt, dict) else tt, "seats": list(labels)}


def seat_url(event_id, tt_id):
    return f"/api/events/{event_id}/ticket-types/{tt_id}/seats"


def seat_map(client, event_id, tt_id, limit=100, headers=None):
    pages = walk_pages(client, seat_url(event_id, tt_id), limit=limit, headers=headers)
    items = [item for page in pages for item in page["items"]]
    assert all(set(i) == {"label", "status"} for i in items), items
    assert all(i["status"] in {"available", "held", "sold"} for i in items), items
    return items
