"""Events and ticket types contract: E1-E8, E10-E13, and the P1 part of E15.

Scope (DECISIONS P-3, P-4): E9 (cancelled events locked) is P3; E14, the
held/sold part of E15 and E16 are P2. Here `test_remaining` only checks that a
fresh ticket type has `remaining == quantity`, also after quantity PATCHes.
Cancelled-event cases of E11 are P3.

Note (E10): public list items are bare event objects (the spec says "list of
published events"); the detail route returns {event, ticket_types}.
Note (E13): sales_start/sales_end without an offset are UTC (DECISIONS 28).
Note (E2): only clearly non-IANA names are tested as unknown; case variants of
real zone names are not tested.
"""

from __future__ import annotations

from conftest import (
    DEFAULT_EVENT,
    DEFAULT_TICKET_TYPE,
    assert_error,
    assert_event_shape,
    assert_json,
    assert_page,
    assert_ticket_type_shape,
    assert_ts,
    auth,
    create_event,
    create_org,
    create_ticket_type,
    new_member,
    owner_with_org,
    publish,
    published_event,
    random_id,
    register_user,
    walk_pages,
)


def _ev_path(org_id, event_id=""):
    base = f"/api/orgs/{org_id}/events"
    return f"{base}/{event_id}" if event_id else base


def _tt_path(org_id, event_id, tt_id=""):
    base = f"/api/orgs/{org_id}/events/{event_id}/ticket-types"
    return f"{base}/{tt_id}" if tt_id else base


def _post_event(client, _token, _org_id, **overrides):
    """POST an event; an override of `...` drops that field from the body."""
    body = {**DEFAULT_EVENT, **overrides}
    body = {k: v for k, v in body.items() if v is not ...}
    return client.post(_ev_path(_org_id), json=body, headers=auth(_token))


def _post_tt(client, _token, _org_id, _event_id, **overrides):
    """POST a ticket type; an override of `...` drops that field from the body."""
    body = {**DEFAULT_TICKET_TYPE, **overrides}
    body = {k: v for k, v in body.items() if v is not ...}
    return client.post(_tt_path(_org_id, _event_id), json=body, headers=auth(_token))


def _detail(client, token, org_id, event_id) -> dict:
    r = client.get(_ev_path(org_id, event_id), headers=auth(token))
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    body = r.json()
    assert set(body.keys()) == {"event", "ticket_types"}, body
    return body


def _org_events(client, token, org_id) -> list[dict]:
    items = []
    for page in walk_pages(client, _ev_path(org_id), headers=auth(token), limit=100):
        items.extend(page["items"])
    return items


def _public_events(client, slug) -> list[dict]:
    items = []
    for page in walk_pages(client, "/api/events", params={"org": slug}, limit=100):
        items.extend(page["items"])
    return items


# --------------------------------------------------------------------------
# E1
# --------------------------------------------------------------------------

def test_event_create(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]

    r = _post_event(client, o_tok, oid, title="Opening", description="Doors at 7")
    assert r.status_code == 201, f"{r.status_code} {r.text}"
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == {"event"}, body
    ev = body["event"]
    assert_event_shape(ev, org_id=oid, status="draft")
    assert ev["title"] == "Opening"
    assert ev["description"] == "Doors at 7"
    assert ev["timezone"] == "America/Toronto"
    assert ev["starts_at_local"] == "2027-06-01T19:00"
    assert ev["ends_at_local"] == "2027-06-01T22:00"
    assert ev["cover_url"] is None

    # Staff can create too.
    _, s_tok = new_member(client, o_tok, oid, "staff")
    r = _post_event(client, s_tok, oid, title="Staff event")
    assert r.status_code == 201, f"{r.status_code} {r.text}"
    assert_event_shape(r.json()["event"], org_id=oid, status="draft")

    # Description is optional and defaults to "" (DECISIONS 25).
    r = _post_event(client, o_tok, oid, description=...)
    assert r.status_code == 201, f"{r.status_code} {r.text}"
    assert r.json()["event"]["description"] == ""

    # Events in the past are allowed (DECISIONS 25).
    r = _post_event(client, o_tok, oid, starts_at_local="2020-01-01T10:00", ends_at_local="2020-01-01T12:00")
    assert r.status_code == 201, f"{r.status_code} {r.text}"

    # Validation.
    bad_bodies = [
        {"title": ...}, {"title": ""}, {"title": "   "}, {"title": "t" * 201}, {"title": 7},
        {"title": None}, {"description": "d" * 10001}, {"description": 3},
        {"timezone": ...}, {"starts_at_local": ...}, {"ends_at_local": ...},
        {"starts_at_local": "2027-06-01T19:00Z"}, {"starts_at_local": "2027-06-01T19:00+02:00"},
        {"starts_at_local": "2027-06-01 19:00"}, {"starts_at_local": "2027-02-30T19:00"},
        {"starts_at_local": "2027-06-01T25:00"}, {"starts_at_local": "2027-06-01T19:00:00.5"},
        {"starts_at_local": "tomorrow"}, {"starts_at_local": 1780000000}, {"starts_at_local": ""},
        {"unexpected": "field"},
    ]
    for overrides in bad_bodies:
        r = _post_event(client, o_tok, oid, **overrides)
        assert_error(r, 400, "validation_error")
    r = client.post(_ev_path(oid), content=b"[1,2", headers={**auth(o_tok), "Content-Type": "application/json"})
    assert_error(r, 400, "validation_error")
    r = client.post(_ev_path(oid), json=[DEFAULT_EVENT], headers=auth(o_tok))
    assert_error(r, 400, "validation_error")

    # A 200-character title is fine.
    assert _post_event(client, o_tok, oid, title="t" * 200).status_code == 201

    # Outsider 404, unknown org 404, no token 401.
    _, x_tok = register_user(client)
    assert_error(_post_event(client, x_tok, oid), 404, "not_found")
    assert_error(_post_event(client, o_tok, random_id()), 404, "not_found")
    assert_error(client.post(_ev_path(oid), json=DEFAULT_EVENT), 401, "unauthenticated")

    # Only the valid ones exist: 5 created above, all drafts.
    events = _org_events(client, o_tok, oid)
    assert len(events) == 5, [e["title"] for e in events]
    assert all(e["status"] == "draft" for e in events)


# --------------------------------------------------------------------------
# E2
# --------------------------------------------------------------------------

def test_tz_unknown(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    for tz in ("Mars/Olympus_Mons", "Not/A_Zone", "America/Atlantis", "UTC+5", "GMT+25",
               "../../etc/passwd", "", " America/Toronto", "America/Toronto/Extra"):
        assert_error(_post_event(client, tok, oid, timezone=tz), 400, "validation_error")
    for tz in (5, None, ["America/Toronto"]):
        assert_error(_post_event(client, tok, oid, timezone=tz), 400, "validation_error")

    # Real zones are accepted.
    ev = create_event(client, tok, oid, timezone="Asia/Kolkata")
    assert ev["timezone"] == "Asia/Kolkata"
    assert ev["starts_at"] == "2027-06-01T13:30:00Z"
    create_event(client, tok, oid, timezone="UTC")
    create_event(client, tok, oid, timezone="Europe/London")

    # PATCH to an unknown zone is 400 and changes nothing.
    r = client.patch(_ev_path(oid, ev["id"]), json={"timezone": "Mars/Olympus_Mons"}, headers=auth(tok))
    assert_error(r, 400, "validation_error")
    assert _detail(client, tok, oid, ev["id"])["event"] == ev


# --------------------------------------------------------------------------
# E3
# --------------------------------------------------------------------------

def test_event_times_both(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    cases = [
        # tz, start local, end local, start UTC, end UTC
        ("America/Toronto", "2027-03-14T10:00", "2027-03-14T12:00", "2027-03-14T14:00:00Z", "2027-03-14T16:00:00Z"),
        ("America/Toronto", "2027-07-01T19:00", "2027-07-01T23:30", "2027-07-01T23:00:00Z", "2027-07-02T03:30:00Z"),
        ("America/Toronto", "2027-01-15T19:00:30", "2027-01-15T21:00:00", "2027-01-16T00:00:30Z", "2027-01-16T02:00:00Z"),
        ("Asia/Kolkata", "2027-06-01T19:00", "2027-06-01T20:15", "2027-06-01T13:30:00Z", "2027-06-01T14:45:00Z"),
        ("Asia/Tokyo", "2027-03-14T10:00", "2027-03-15T10:00", "2027-03-14T01:00:00Z", "2027-03-15T01:00:00Z"),
        ("UTC", "2027-12-31T23:00", "2028-01-01T01:00", "2027-12-31T23:00:00Z", "2028-01-01T01:00:00Z"),
    ]
    for tz, sl, el, su, eu in cases:
        ev = create_event(client, tok, oid, timezone=tz, starts_at_local=sl, ends_at_local=el)
        assert_event_shape(ev)
        # Local strings are echoed as sent, UTC values are exact strings.
        assert (ev["timezone"], ev["starts_at_local"], ev["ends_at_local"]) == (tz, sl, el), ev
        assert (ev["starts_at"], ev["ends_at"]) == (su, eu), (tz, sl, ev)
        # The member detail and list agree.
        detail = _detail(client, tok, oid, ev["id"])
        assert detail["event"] == ev
        assert detail["ticket_types"] == []
    listed = {e["id"]: e for e in _org_events(client, tok, oid)}
    assert len(listed) == len(cases)
    for e in listed.values():
        assert_event_shape(e, org_id=oid)


# --------------------------------------------------------------------------
# E4
# --------------------------------------------------------------------------

def test_dst_gap(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]

    # Spring forward in Toronto, 2027-03-14 02:00-02:59 does not exist.
    for sl, el in (("2027-03-14T02:30", "2027-03-14T05:00"), ("2027-03-14T02:00", "2027-03-14T05:00"),
                   ("2027-03-14T02:59:59", "2027-03-14T05:00"), ("2027-03-14T00:30", "2027-03-14T02:30")):
        r = _post_event(client, tok, oid, starts_at_local=sl, ends_at_local=el)
        assert_error(r, 400, "invalid_local_time")
    # London gap 2027-03-28 01:00-01:59.
    r = _post_event(client, tok, oid, timezone="Europe/London",
                    starts_at_local="2027-03-28T01:30", ends_at_local="2027-03-28T05:00")
    assert_error(r, 400, "invalid_local_time")

    # Either side of the gap is fine.
    ev = create_event(client, tok, oid, starts_at_local="2027-03-14T01:59", ends_at_local="2027-03-14T03:00")
    assert ev["starts_at"] == "2027-03-14T06:59:00Z"
    assert ev["ends_at"] == "2027-03-14T07:00:00Z"

    # PATCH into the gap is 400 invalid_local_time and changes nothing.
    for field in ("starts_at_local", "ends_at_local"):
        r = client.patch(_ev_path(oid, ev["id"]), json={field: "2027-03-14T02:30"}, headers=auth(tok))
        assert_error(r, 400, "invalid_local_time")
    assert _detail(client, tok, oid, ev["id"])["event"] == ev

    # PATCH of timezone alone re-checks the gap for the stored local times.
    utc_ev = create_event(client, tok, oid, timezone="UTC",
                          starts_at_local="2027-03-14T02:30", ends_at_local="2027-03-14T04:00")
    assert utc_ev["starts_at"] == "2027-03-14T02:30:00Z"
    r = client.patch(_ev_path(oid, utc_ev["id"]), json={"timezone": "America/Toronto"}, headers=auth(tok))
    assert_error(r, 400, "invalid_local_time")
    assert _detail(client, tok, oid, utc_ev["id"])["event"] == utc_ev


# --------------------------------------------------------------------------
# E5
# --------------------------------------------------------------------------

def test_dst_fold_earlier(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]

    # Fall back in Toronto: 01:00-01:59 on 2027-11-07 happens twice; take EDT (-4).
    ev = create_event(client, tok, oid, starts_at_local="2027-11-07T01:30", ends_at_local="2027-11-07T03:00")
    assert ev["starts_at"] == "2027-11-07T05:30:00Z", ev
    assert ev["ends_at"] == "2027-11-07T08:00:00Z", ev
    assert ev["starts_at_local"] == "2027-11-07T01:30"

    ev2 = create_event(client, tok, oid, starts_at_local="2027-11-07T01:00", ends_at_local="2027-11-07T01:59")
    assert (ev2["starts_at"], ev2["ends_at"]) == ("2027-11-07T05:00:00Z", "2027-11-07T05:59:00Z"), ev2

    # London fall back 2027-10-31: 01:30 earlier occurrence is BST (+1).
    ev3 = create_event(client, tok, oid, timezone="Europe/London",
                       starts_at_local="2027-10-31T01:30", ends_at_local="2027-10-31T04:00")
    assert ev3["starts_at"] == "2027-10-31T00:30:00Z", ev3

    # PATCH into the fold also resolves to the earlier time.
    base = create_event(client, tok, oid, starts_at_local="2027-11-06T20:00", ends_at_local="2027-11-07T03:00")
    r = client.patch(_ev_path(oid, base["id"]), json={"ends_at_local": "2027-11-07T01:45"}, headers=auth(tok))
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert r.json()["event"]["ends_at"] == "2027-11-07T05:45:00Z"


# --------------------------------------------------------------------------
# E6
# --------------------------------------------------------------------------

def test_end_after_start(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]

    for sl, el in (("2027-06-01T19:00", "2027-06-01T19:00"),      # equal
                   ("2027-06-01T19:00", "2027-06-01T18:59"),      # before
                   ("2027-06-02T00:00", "2027-06-01T23:00"),      # previous day
                   ("2027-11-07T01:50", "2027-11-07T01:10")):     # both in the fold, earlier
        assert_error(_post_event(client, tok, oid, starts_at_local=sl, ends_at_local=el), 400, "validation_error")

    # One second later is fine.
    ev = create_event(client, tok, oid, starts_at_local="2027-06-01T19:00:00", ends_at_local="2027-06-01T19:00:01")
    assert ev["ends_at"] == "2027-06-01T23:00:01Z"

    # PATCH that would invert the range is 400 and changes nothing.
    ev = create_event(client, tok, oid)
    for patch in ({"ends_at_local": "2027-06-01T18:00"}, {"starts_at_local": "2027-06-01T23:00"},
                  {"starts_at_local": "2027-06-01T22:00"},
                  {"starts_at_local": "2027-06-02T10:00", "ends_at_local": "2027-06-02T09:00"}):
        r = client.patch(_ev_path(oid, ev["id"]), json=patch, headers=auth(tok))
        assert_error(r, 400, "validation_error")
    assert _detail(client, tok, oid, ev["id"])["event"] == ev

    # Moving both together is fine.
    r = client.patch(_ev_path(oid, ev["id"]),
                     json={"starts_at_local": "2027-06-02T10:00", "ends_at_local": "2027-06-02T12:00"},
                     headers=auth(tok))
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert (r.json()["event"]["starts_at"], r.json()["event"]["ends_at"]) == \
        ("2027-06-02T14:00:00Z", "2027-06-02T16:00:00Z")


# --------------------------------------------------------------------------
# E7
# --------------------------------------------------------------------------

def test_event_patch_partial(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    ev = create_event(client, tok, oid, title="Original", description="Desc",
                      starts_at_local="2027-03-14T10:00", ends_at_local="2027-03-14T12:00")
    assert (ev["starts_at"], ev["ends_at"]) == ("2027-03-14T14:00:00Z", "2027-03-14T16:00:00Z")
    path = _ev_path(oid, ev["id"])

    def patch(body, token=tok):
        r = client.patch(path, json=body, headers=auth(token))
        assert r.status_code == 200, f"PATCH {body}: {r.status_code} {r.text}"
        assert_json(r)
        assert set(r.json().keys()) == {"event"}, r.json()
        out = r.json()["event"]
        assert_event_shape(out, org_id=oid, status="draft")
        assert _detail(client, tok, oid, ev["id"])["event"] == out, "PATCH result not persisted"
        return out

    # Title only.
    cur = patch({"title": "Renamed"})
    assert cur == {**ev, "title": "Renamed"}, cur

    # Description only.
    prev, cur = cur, patch({"description": "New description"})
    assert cur == {**prev, "description": "New description"}

    # Start only: starts_at recomputed, end untouched.
    prev, cur = cur, patch({"starts_at_local": "2027-03-14T11:00"})
    assert cur == {**prev, "starts_at_local": "2027-03-14T11:00", "starts_at": "2027-03-14T15:00:00Z"}

    # Timezone only: both UTC values recomputed from the stored local strings.
    prev, cur = cur, patch({"timezone": "Europe/London"})
    assert cur == {**prev, "timezone": "Europe/London",
                   "starts_at": "2027-03-14T11:00:00Z", "ends_at": "2027-03-14T12:00:00Z"}, cur
    prev, cur = cur, patch({"timezone": "Asia/Tokyo"})
    assert cur == {**prev, "timezone": "Asia/Tokyo",
                   "starts_at": "2027-03-14T02:00:00Z", "ends_at": "2027-03-14T03:00:00Z"}, cur
    prev, cur = cur, patch({"timezone": "America/Toronto"})
    assert (cur["starts_at"], cur["ends_at"]) == ("2027-03-14T15:00:00Z", "2027-03-14T16:00:00Z")

    # Empty body is a no-op (DECISIONS 26).
    prev, cur = cur, patch({})
    assert cur == prev

    # Staff can PATCH.
    _, s_tok = new_member(client, tok, oid, "staff")
    prev, cur = cur, patch({"title": "By staff"}, token=s_tok)
    assert cur == {**prev, "title": "By staff"}

    # Invalid PATCH bodies: 400 and nothing changes.
    for bad in ({"title": None}, {"title": ""}, {"timezone": None}, {"starts_at_local": None},
                {"description": None}, {"status": "published"}, {"id": random_id()},
                {"org_id": random_id()}, {"starts_at": "2027-01-01T00:00:00Z"}, {"title": 1}):
        r = client.patch(path, json=bad, headers=auth(tok))
        assert_error(r, 400, "validation_error")
    assert _detail(client, tok, oid, ev["id"])["event"] == cur

    # Published events can still be edited (DECISIONS 26); status stays published.
    create_ticket_type(client, tok, oid, ev["id"])
    pub = publish(client, tok, oid, ev["id"])
    r = client.patch(path, json={"title": "Live"}, headers=auth(tok))
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert r.json()["event"] == {**pub, "title": "Live"}

    # Outsider 404, unknown event 404, no token 401.
    _, x_tok = register_user(client)
    assert_error(client.patch(path, json={"title": "x"}, headers=auth(x_tok)), 404, "not_found")
    assert_error(client.patch(_ev_path(oid, random_id()), json={"title": "x"}, headers=auth(tok)),
                 404, "not_found")
    assert_error(client.patch(path, json={"title": "x"}), 401, "unauthenticated")


# --------------------------------------------------------------------------
# E8
# --------------------------------------------------------------------------

def test_publish_rules(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    ev = create_event(client, tok, oid)
    pub_path = f"{_ev_path(oid, ev['id'])}/publish"

    # No ticket types: 409 no_ticket_types, still draft.
    assert_error(client.post(pub_path, headers=auth(tok)), 409, "no_ticket_types")
    assert _detail(client, tok, oid, ev["id"])["event"]["status"] == "draft"

    # With a ticket type: 200 {event} published.
    create_ticket_type(client, tok, oid, ev["id"])
    r = client.post(pub_path, headers=auth(tok))
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert_json(r)
    assert set(r.json().keys()) == {"event"}
    pub = r.json()["event"]
    assert_event_shape(pub, org_id=oid, status="published")
    assert pub == {**ev, "status": "published"}, pub

    # Republish: 200 and nothing changes.
    r = client.post(pub_path, headers=auth(tok))
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert r.json() == {"event": pub}
    assert _detail(client, tok, oid, ev["id"])["event"] == pub

    # Staff can publish.
    _, s_tok = new_member(client, tok, oid, "staff")
    ev2 = create_event(client, s_tok, oid)
    assert_error(client.post(f"{_ev_path(oid, ev2['id'])}/publish", headers=auth(s_tok)), 409, "no_ticket_types")
    create_ticket_type(client, s_tok, oid, ev2["id"])
    assert publish(client, s_tok, oid, ev2["id"])["status"] == "published"

    # Outsider 404 (and the draft stays a draft), unknown event 404, no token 401.
    _, x_tok = register_user(client)
    ev3 = create_event(client, tok, oid)
    create_ticket_type(client, tok, oid, ev3["id"])
    p3 = f"{_ev_path(oid, ev3['id'])}/publish"
    assert_error(client.post(p3, headers=auth(x_tok)), 404, "not_found")
    assert_error(client.post(p3), 401, "unauthenticated")
    assert _detail(client, tok, oid, ev3["id"])["event"]["status"] == "draft"
    assert_error(client.post(f"{_ev_path(oid, random_id())}/publish", headers=auth(tok)), 404, "not_found")


# --------------------------------------------------------------------------
# E10
# --------------------------------------------------------------------------

def test_public_list(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    a, _ = published_event(client, tok, oid, title="A")
    draft = create_event(client, tok, oid, title="Draft")
    draft_with_tt = create_event(client, tok, oid, title="Draft with tt")
    create_ticket_type(client, tok, oid, draft_with_tt["id"])
    b, _ = published_event(client, tok, oid, title="B")

    _, tok2, org2 = owner_with_org(client)
    c, _ = published_event(client, tok2, org2["id"], title="C")

    # ?org=slug: published only, this org only, oldest first, no auth needed.
    r = client.get("/api/events", params={"org": org["slug"]})
    body = assert_page(r)
    assert body["next_cursor"] is None
    assert [e["id"] for e in body["items"]] == [a["id"], b["id"]], body
    for item, expected in zip(body["items"], (a, b)):
        assert_event_shape(item, org_id=oid, status="published")
        assert item == expected
    assert [e["id"] for e in _public_events(client, org2["slug"])] == [c["id"]]

    # Unknown or malformed slug: empty list (DECISIONS 31 for malformed).
    for slug in ("no-such-org-" + oid[:8], "NOT VALID!!", "a"):
        assert assert_page(client.get("/api/events", params={"org": slug})) == {"items": [], "next_cursor": None}

    # Auth header is ignored, even an invalid one (DECISIONS 31).
    for headers in (auth(tok), {"Authorization": "Bearer not-a-token"}):
        r = client.get("/api/events", params={"org": org["slug"]}, headers=headers)
        assert [e["id"] for e in assert_page(r)["items"]] == [a["id"], b["id"]]

    # Unfiltered list: only published events, never our drafts.
    first = assert_page(client.get("/api/events", params={"limit": 100}))
    assert all(e["status"] == "published" for e in first["items"])
    ids = {e["id"] for e in first["items"]}
    assert draft["id"] not in ids and draft_with_tt["id"] not in ids

    # Publishing the draft adds it at its creation position.
    publish(client, tok, oid, draft_with_tt["id"])
    assert [e["id"] for e in _public_events(client, org["slug"])] == [a["id"], draft_with_tt["id"], b["id"]]


# --------------------------------------------------------------------------
# E11
# --------------------------------------------------------------------------

def test_public_detail_404(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    draft = create_event(client, tok, oid)
    create_ticket_type(client, tok, oid, draft["id"])

    # Draft: 404 for anonymous callers and for the owner alike.
    for headers in ({}, auth(tok), {"Authorization": "Bearer junk"}):
        assert_error(client.get(f"/api/events/{draft['id']}", headers=headers), 404, "not_found")
    for bad in (random_id(), "nope", "1"):
        assert_error(client.get(f"/api/events/{bad}"), 404, "not_found")
    # The draft 404 looks exactly like an unknown id.
    assert client.get(f"/api/events/{draft['id']}").json() == client.get(f"/api/events/{random_id()}").json()

    # Once published: 200 {event, ticket_types}, same shape as the member route.
    pub = publish(client, tok, oid, draft["id"])
    r = client.get(f"/api/events/{draft['id']}")
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == {"event", "ticket_types"}, body
    assert body["event"] == pub
    assert len(body["ticket_types"]) == 1
    assert_ticket_type_shape(body["ticket_types"][0], event_id=draft["id"])
    assert body == _detail(client, tok, oid, draft["id"])
    # An invalid token does not turn a public read into a 401.
    r = client.get(f"/api/events/{draft['id']}", headers={"Authorization": "Bearer junk"})
    assert r.status_code == 200, f"{r.status_code} {r.text}"


# --------------------------------------------------------------------------
# E12
# --------------------------------------------------------------------------

def test_member_sees_drafts(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    _, s_tok = new_member(client, tok, oid, "staff")
    d1 = create_event(client, tok, oid, title="Draft 1")
    p1, tt_p1 = published_event(client, tok, oid, title="Published")
    d2 = create_event(client, s_tok, oid, title="Draft 2")
    t1 = create_ticket_type(client, tok, oid, d2["id"], name="Early")
    t2 = create_ticket_type(client, tok, oid, d2["id"], name="Late", price_cents=0)

    for token in (tok, s_tok):
        events = _org_events(client, token, oid)
        assert [e["id"] for e in events] == [d1["id"], p1["id"], d2["id"]]
        assert [e["status"] for e in events] == ["draft", "published", "draft"]
        for e in events:
            assert_event_shape(e, org_id=oid)

        det = _detail(client, token, oid, d2["id"])
        assert det["event"] == d2
        assert [t["id"] for t in det["ticket_types"]] == [t1["id"], t2["id"]]  # oldest first
        assert det["ticket_types"] == [t1, t2]
        assert _detail(client, token, oid, d1["id"]) == {"event": d1, "ticket_types": []}
        assert _detail(client, token, oid, p1["id"]) == {"event": p1, "ticket_types": [tt_p1]}

    # Non-members see nothing.
    _, x_tok = register_user(client)
    assert_error(client.get(_ev_path(oid), headers=auth(x_tok)), 404, "not_found")
    assert_error(client.get(_ev_path(oid, d1["id"]), headers=auth(x_tok)), 404, "not_found")
    assert_error(client.get(_ev_path(oid)), 401, "unauthenticated")
    assert_error(client.get(_ev_path(oid, random_id()), headers=auth(tok)), 404, "not_found")


# --------------------------------------------------------------------------
# E13
# --------------------------------------------------------------------------

def test_tt_bounds(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    ev = create_event(client, tok, oid)
    eid = ev["id"]

    # Full create response.
    r = _post_tt(client, tok, oid, eid, name="VIP", price_cents=12345, quantity=40)
    assert r.status_code == 201, f"{r.status_code} {r.text}"
    assert_json(r)
    assert set(r.json().keys()) == {"ticket_type"}
    tt = r.json()["ticket_type"]
    assert_ticket_type_shape(tt, event_id=eid)
    assert (tt["name"], tt["price_cents"], tt["quantity"], tt["max_per_order"]) == ("VIP", 12345, 40, 10)
    assert tt["sales_start"] is None and tt["sales_end"] is None

    # Boundaries that are accepted.
    ok_cases = [
        {"price_cents": 0}, {"price_cents": 100_000_000}, {"quantity": 1}, {"quantity": 1_000_000},
        {"max_per_order": 1}, {"max_per_order": 1000}, {"name": "n" * 200},
    ]
    for overrides in ok_cases:
        r = _post_tt(client, tok, oid, eid, **overrides)
        assert r.status_code == 201, f"{overrides}: {r.status_code} {r.text}"
        got = r.json()["ticket_type"]
        for k, v in overrides.items():
            assert got[k] == v, (k, got)
            if isinstance(v, int):
                assert type(got[k]) is int
        if "max_per_order" not in overrides:
            assert got["max_per_order"] == 10

    # Boundaries and types that are rejected.
    bad_cases = [
        {"price_cents": -1}, {"price_cents": 100_000_001}, {"price_cents": 1.5}, {"price_cents": 100.0},
        {"price_cents": "100"}, {"price_cents": True}, {"price_cents": None}, {"price_cents": ...},
        {"quantity": 0}, {"quantity": -5}, {"quantity": 1_000_001}, {"quantity": "10"}, {"quantity": 2.0},
        {"quantity": False}, {"quantity": ...},
        {"max_per_order": 0}, {"max_per_order": 1001}, {"max_per_order": "5"}, {"max_per_order": None},
        {"name": ...}, {"name": ""}, {"name": "   "}, {"name": "n" * 201}, {"name": 5},
        {"sales_start": "tomorrow"}, {"sales_end": 1780000000}, {"sales_start": "2027-13-01T00:00:00Z"},
        {"sales_start": "2027-02-01T00:00:00Z", "sales_end": "2027-01-01T00:00:00Z"},
        {"sales_start": "2027-02-01T00:00:00Z", "sales_end": "2027-02-01T00:00:00Z"},
        {"remaining": 5}, {"event_id": random_id()}, {"unexpected": 1},
    ]
    for overrides in bad_cases:
        r = _post_tt(client, tok, oid, eid, **overrides)
        assert_error(r, 400, "validation_error")

    # Sales window in UTC with Z out.
    r = _post_tt(client, tok, oid, eid, sales_start="2027-01-01T05:00:00+05:00", sales_end="2027-05-01T12:30:00Z")
    assert r.status_code == 201, f"{r.status_code} {r.text}"
    win = r.json()["ticket_type"]
    assert (win["sales_start"], win["sales_end"]) == ("2027-01-01T00:00:00Z", "2027-05-01T12:30:00Z")
    r = _post_tt(client, tok, oid, eid, sales_start="2027-01-01T00:00:00", sales_end=None)
    assert r.status_code == 201, f"{r.status_code} {r.text}"
    assert r.json()["ticket_type"]["sales_start"] == "2027-01-01T00:00:00Z"
    assert r.json()["ticket_type"]["sales_end"] is None

    # PATCH: bounds apply, only sent fields change.
    path = _tt_path(oid, eid, tt["id"])
    for bad in ({"quantity": 0}, {"max_per_order": 1001}, {"price_cents": -1}, {"price_cents": 100_000_001},
                {"name": ""}, {"name": None}, {"quantity": None}, {"unexpected": True}):
        assert_error(client.patch(path, json=bad, headers=auth(tok)), 400, "validation_error")
    r = client.patch(path, json={"price_cents": 999}, headers=auth(tok))
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert set(r.json().keys()) == {"ticket_type"}
    assert r.json()["ticket_type"] == {**tt, "price_cents": 999}
    r = client.patch(path, json={"max_per_order": 1000, "name": "VIP+"}, headers=auth(tok))
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert r.json()["ticket_type"] == {**tt, "price_cents": 999, "max_per_order": 1000, "name": "VIP+"}
    # Window PATCH uses merged values: end before the existing start is 400; null clears.
    wpath = _tt_path(oid, eid, win["id"])
    assert_error(client.patch(wpath, json={"sales_end": "2026-12-31T00:00:00Z"}, headers=auth(tok)),
                 400, "validation_error")
    r = client.patch(wpath, json={"sales_start": None}, headers=auth(tok))
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert r.json()["ticket_type"]["sales_start"] is None
    assert r.json()["ticket_type"]["sales_end"] == "2027-05-01T12:30:00Z"

    # Staff can create and edit; outsiders get 404; unknown ids 404; no token 401.
    _, s_tok = new_member(client, tok, oid, "staff")
    staff_tt = create_ticket_type(client, s_tok, oid, eid, name="Staff made")
    r = client.patch(_tt_path(oid, eid, staff_tt["id"]), json={"quantity": 7}, headers=auth(s_tok))
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    _, x_tok = register_user(client)
    assert_error(_post_tt(client, x_tok, oid, eid), 404, "not_found")
    assert_error(client.patch(path, json={"quantity": 7}, headers=auth(x_tok)), 404, "not_found")
    assert_error(_post_tt(client, tok, oid, random_id()), 404, "not_found")
    assert_error(client.patch(_tt_path(oid, eid, random_id()), json={"quantity": 7}, headers=auth(tok)),
                 404, "not_found")
    assert_error(client.post(_tt_path(oid, eid), json=DEFAULT_TICKET_TYPE), 401, "unauthenticated")


# --------------------------------------------------------------------------
# E15 (P1 part)
# --------------------------------------------------------------------------

def test_remaining(client):
    _, tok, org = owner_with_org(client)
    oid = org["id"]
    ev = create_event(client, tok, oid)
    tt = create_ticket_type(client, tok, oid, ev["id"], quantity=120)
    assert tt["remaining"] == 120 and type(tt["remaining"]) is int

    path = _tt_path(oid, ev["id"], tt["id"])
    for q in (50, 1, 1_000_000, 75):
        r = client.patch(path, json={"quantity": q}, headers=auth(tok))
        assert r.status_code == 200, f"{r.status_code} {r.text}"
        got = r.json()["ticket_type"]
        assert (got["quantity"], got["remaining"]) == (q, q), got

    # Unrelated PATCH leaves remaining alone.
    r = client.patch(path, json={"price_cents": 1}, headers=auth(tok))
    assert r.json()["ticket_type"]["remaining"] == 75

    # The member and public detail agree.
    det = _detail(client, tok, oid, ev["id"])
    assert det["ticket_types"][0]["remaining"] == 75
    publish(client, tok, oid, ev["id"])
    pub = client.get(f"/api/events/{ev['id']}").json()
    assert pub["ticket_types"][0]["quantity"] == 75
    assert pub["ticket_types"][0]["remaining"] == 75
