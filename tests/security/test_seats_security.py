"""Seat route parent scoping, error priority and response privacy (R5/R6/R9)."""
from conftest import (
    assert_error, auth, cancel_event, create_event, create_ticket_type,
    owner_with_org, post_order, random_id, register_user,
)
from seat_helpers import seat_line, seat_map, seat_url, seated_type, venue


def test_seat_map_scoping_and_priority(client):
    owner, oid, eid, tt = venue(client)
    _, _, other_eid, other_tt = venue(client)
    draft = create_event(client, owner, oid)
    draft_tt = seated_type(client, owner, oid, draft["id"])
    ga = create_ticket_type(client, owner, oid, eid)
    bad_pairs = [(eid, other_tt["id"]), (other_eid, tt["id"]),
                 (draft["id"], draft_tt["id"]), (eid, ga["id"]),
                 (random_id(), tt["id"]), (eid, random_id()), ("x", tt["id"]), (eid, "x")]
    for event_id, tt_id in bad_pairs:
        for headers in ({}, auth(owner), {"Authorization": "Bearer invalid"}):
            # Missing resources win over malformed pagination; public auth is ignored.
            r = client.get(seat_url(event_id, tt_id), params={"cursor": "broken"}, headers=headers)
            assert_error(r, 404, "not_found")
    path = seat_url(eid, tt["id"])
    assert_error(client.get(path, params={"cursor": "broken"}), 400, "validation_error")
    for headers in ({}, auth(owner), {"Authorization": "Bearer invalid"}):
        items = seat_map(client, eid, tt["id"], headers=headers)
        assert all(set(s) == {"label", "status"} for s in items), items
    assert cancel_event(client, owner, oid, eid).status_code == 200
    assert_error(client.get(path), 404, "not_found")


def test_seat_order_resource_priority(client):
    owner, oid, eid, tt = venue(client)
    _, _, other_eid, other_tt = venue(client)
    _, buyer = register_user(client)
    draft = create_event(client, owner, oid)
    for event_id in (eid, draft["id"], random_id(), "not-an-id"):
        assert_error(post_order(client, None, event_id, [seat_line(tt, "A1", "a1")]),
                     401, "unauthenticated")
    for event_id in (draft["id"], random_id(), "not-an-id"):
        assert_error(post_order(client, buyer, event_id, [seat_line(tt, "A1", "a1")]),
                     404, "not_found")
    # A ticket type from another event is a validation error without leaking its seats.
    assert_error(post_order(client, buyer, eid, [seat_line(other_tt, "A1")]),
                 400, "validation_error")
    assert_error(post_order(client, buyer, other_eid, [seat_line(tt, "A1")]),
                 400, "validation_error")
    assert all(s["status"] == "available" for s in seat_map(client, eid, tt["id"]))
