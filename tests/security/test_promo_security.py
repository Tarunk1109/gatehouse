"""Tenancy, error priority and team visibility for the PB2 promo code routes: R5, R6, TA12.

Routes: POST/GET /orgs/{o}/events/{e}/promo-codes, PATCH .../promo-codes/{p}, plus the
`promo_code` field of POST /events/{e}/orders.

R5 order: 401 > 404 > 403 > 400 > 409.
Note (R5): promo route checks are org 404 > event not visible 404 > promo not in that
event 404 (PATCH) > role 403 > body 400 > event_cancelled 409 > promo_code_taken /
max_redemptions_below_used 409 (DECISIONS 95). Owner and staff can both manage promo
codes and every staff member who can see an event may write it, so these routes have
no 403 case: a staff member with a bad body gets 400, not 403.
Note (R5): on the order route, invalid_promo_code (400) comes after the other 400s and
before every 409; sold_out comes before promo_code_already_used and
promo_code_exhausted (DECISIONS 99).
Note (R6): another event's ticket type in `ticket_type_ids` is a 400 (spec), also when
it belongs to another tenant: it is a body value, not a path resource.
Note (TA12): an event a staff member can't see is 404 on all three promo routes,
with the same body as an unknown event; visible events give 2xx (no 403 exists).
Public order creation with a code is not affected by teams (Addendum A rule 9).
"""

from __future__ import annotations

from conftest import (
    TeamOrg,
    assert_error,
    auth,
    cancel_event,
    create_event,
    create_promo,
    create_ticket_type,
    lines,
    list_me_orders,
    list_promos,
    new_code,
    new_member,
    owner_with_org,
    patch_promo,
    post_promo,
    post_promo_order,
    promo_url,
    public_remaining,
    random_id,
    register_user,
    sale_event,
    staff_in_teams,
)

BAD_JSON = b'{"code": nope'
JSON_CT = {"Content-Type": "application/json"}


def _send(client, method, path, token=None, body=None, raw=None, headers=None):
    h = dict(headers or {})
    if token is not None:
        h.update(auth(token))
    if raw is not None:
        h.update(JSON_CT)
        return client.request(method, path, content=raw, headers=h)
    if body is not None:
        return client.request(method, path, json=body, headers=h)
    return client.request(method, path, headers=h)


def _routes(org_id, event_id, promo_id):
    """The 3 promo routes as (method, path, has_body). The list carries ?limit=0."""
    return [
        ("POST", promo_url(org_id, event_id), True),
        ("GET", promo_url(org_id, event_id) + "?limit=0", False),
        ("PATCH", promo_url(org_id, event_id, promo_id), True),
    ]


def _valid_body():
    return {"code": new_code("N"), "discount_type": "percent", "discount_value": 10}


class PromoTenant:
    def __init__(self, client):
        self.owner, self.o_tok, self.org = owner_with_org(client)
        self.oid = self.org["id"]
        self.staff, self.s_tok = new_member(client, self.o_tok, self.oid, "staff")
        self.ev, (self.tt, self.scarce) = sale_event(client, self.o_tok, self.oid, [
            {"name": "GA", "price_cents": 1000, "quantity": 50},
            {"name": "Scarce", "price_cents": 500, "quantity": 1},
        ])
        self.eid = self.ev["id"]
        self.promo = create_promo(client, self.o_tok, self.oid, self.eid, code="TAKEN-CODE", max_redemptions=2)
        self.ev2, (self.tt2,) = sale_event(client, self.o_tok, self.oid, [{"name": "Two"}])
        self.promo2 = create_promo(client, self.o_tok, self.oid, self.ev2["id"], code="SECOND-EVENT")
        self.draft = create_event(client, self.o_tok, self.oid, title="Draft")
        self.d_tt = create_ticket_type(client, self.o_tok, self.oid, self.draft["id"])
        self.d_promo = create_promo(client, self.o_tok, self.oid, self.draft["id"], code="DRAFT-CODE")
        self.gone, (self.g_tt,) = sale_event(client, self.o_tok, self.oid, [{"name": "Gone"}])
        self.g_promo = create_promo(client, self.o_tok, self.oid, self.gone["id"], code="GONE-CODE")
        assert cancel_event(client, self.o_tok, self.oid, self.gone["id"]).status_code == 200
        # Two redemptions of TAKEN-CODE (its max), and the scarce ticket type sold out.
        self.buyer, self.b_tok = register_user(client)
        self.buyer2, self.b2_tok = register_user(client)
        for tok in (self.b_tok, self.b2_tok):
            r = post_promo_order(client, tok, self.eid, lines((self.tt, 1)), code="taken-code")
            assert r.status_code == 201, r.text
        r = post_promo_order(client, self.b_tok, self.eid, lines((self.scarce, 1)))
        assert r.status_code == 201, r.text
        # Org B with its own staff, event and promo code.
        self.outsider, self.x_tok, self.org_b = owner_with_org(client)
        self.bid = self.org_b["id"]
        self.xs, self.xs_tok = new_member(client, self.x_tok, self.bid, "staff")
        self.ev_b, (self.tt_b,) = sale_event(client, self.x_tok, self.bid, [{"price_cents": 600}])
        self.promo_b = create_promo(client, self.x_tok, self.bid, self.ev_b["id"], code="BRAVO-ONLY")

    def snapshot(self, client):
        a = [list_promos(client, self.o_tok, self.oid, e)
             for e in (self.eid, self.ev2["id"], self.draft["id"], self.gone["id"])]
        b = list_promos(client, self.x_tok, self.bid, self.ev_b["id"])
        return (a, b, public_remaining(client, self.eid), public_remaining(client, self.ev_b["id"]),
                [len(list_me_orders(client, t)) for t in (self.b_tok, self.b2_tok, self.s_tok)])


# --------------------------------------------------------------------------
# R5
# --------------------------------------------------------------------------

def test_error_priority_matrix_promo(client):
    t = PromoTenant(client)
    oid, eid, pid = t.oid, t.eid, t.promo["id"]
    o_tok, s_tok, b_tok, x_tok, xs_tok = t.o_tok, t.s_tok, t.b_tok, t.x_tok, t.xs_tok
    before = t.snapshot(client)

    # 1. 401 first, whatever the ids and bodies.
    for ids in ((random_id(), random_id(), random_id()), (oid, eid, pid), ("x", "y", "z"),
                (oid, t.gone["id"], t.g_promo["id"]), (t.bid, t.ev_b["id"], t.promo_b["id"])):
        for method, path, has_body in _routes(*ids):
            for headers in ({}, {"Authorization": "Bearer not-a-real-token"}, {"Authorization": "Basic abc"}):
                r = _send(client, method, path, raw=BAD_JSON if has_body else None, headers=headers)
                assert_error(r, 401, "unauthenticated")
    assert_error(post_promo_order(client, None, eid, lines((t.scarce, 1)), code="NOPE-NOPE"), 401,
                 "unauthenticated")
    assert_error(post_promo_order(client, None, t.draft["id"], lines((t.d_tt, 1)), code=5, key=None), 401,
                 "unauthenticated")

    # 2. 404 before 403, 400 and 409.
    # Outsiders (org B's owner and staff) and an attendee who bought: 404 even with bad bodies.
    for tok in (x_tok, xs_tok, b_tok):
        for method, path, has_body in _routes(oid, eid, pid):
            assert_error(_send(client, method, path, token=tok, raw=BAD_JSON if has_body else None),
                         404, "not_found")
        assert_error(post_promo(client, tok, oid, t.gone["id"]), 404, "not_found")             # would be 409
        assert_error(post_promo(client, tok, oid, eid, code="TAKEN-CODE"), 404, "not_found")   # would be 409
        assert_error(patch_promo(client, tok, oid, eid, pid, {"max_redemptions": 1}), 404, "not_found")
    # Members: unknown org, unknown or malformed event, unknown or malformed promo, a promo of
    # another event, another org's event: 404 even with bad bodies.
    for tok in (o_tok, s_tok):
        for bad in (random_id(), "not-an-id"):
            for method, path, has_body in _routes(oid, bad, pid):
                assert_error(_send(client, method, path, token=tok, raw=BAD_JSON if has_body else None),
                             404, "not_found")
            assert_error(_send(client, "PATCH", promo_url(oid, eid, bad), token=tok, raw=BAD_JSON),
                         404, "not_found")
            assert_error(patch_promo(client, tok, oid, eid, bad, {"max_redemptions": 0}), 404, "not_found")
        for method, path, has_body in _routes(random_id(), eid, pid):
            assert_error(_send(client, method, path, token=tok, raw=BAD_JSON if has_body else None),
                         404, "not_found")
        for other in (t.promo2["id"], t.d_promo["id"], t.g_promo["id"], t.promo_b["id"]):
            assert_error(_send(client, "PATCH", promo_url(oid, eid, other), token=tok, raw=BAD_JSON),
                         404, "not_found")
            assert_error(patch_promo(client, tok, oid, eid, other, {"code": "X"}), 404, "not_found")
        for method, path, has_body in _routes(oid, t.ev_b["id"], t.promo_b["id"]):
            assert_error(_send(client, method, path, token=tok, raw=BAD_JSON if has_body else None),
                         404, "not_found")
    # Order route: an unpublished or unknown event is 404 before any promo 400/409.
    for e, tt in ((t.draft["id"], t.d_tt["id"]), (t.gone["id"], t.g_tt["id"]), (random_id(), t.tt["id"])):
        assert_error(post_promo_order(client, b_tok, e, lines((tt, 1)), code="NOPE-NOPE"), 404, "not_found")
        assert_error(post_promo_order(client, b_tok, e, lines((tt, 1)), code=5), 404, "not_found")
    assert_error(post_promo_order(client, b_tok, t.draft["id"], lines((t.d_tt, 1)), code="DRAFT-CODE"),
                 404, "not_found")

    # 3. No 403 exists on these routes: staff with problems get the 400 or 409 directly.
    assert_error(_send(client, "POST", promo_url(oid, eid), token=s_tok, raw=BAD_JSON), 400, "validation_error")
    assert_error(post_promo(client, s_tok, oid, eid, code="TAKEN-CODE"), 409, "promo_code_taken")
    assert_error(patch_promo(client, s_tok, oid, eid, pid, {"max_redemptions": 1}), 409,
                 "max_redemptions_below_used")

    # 4. 400 before 409.
    for tok in (o_tok, s_tok):
        g, gp = t.gone["id"], t.g_promo["id"]
        assert_error(_send(client, "POST", promo_url(oid, g), token=tok, raw=BAD_JSON), 400, "validation_error")
        assert_error(post_promo(client, tok, oid, g, discount_value=0), 400, "validation_error")
        assert_error(post_promo(client, tok, oid, g, code="GONE-CODE", foo=1), 400, "validation_error")
        assert_error(_send(client, "PATCH", promo_url(oid, g, gp), token=tok, raw=BAD_JSON), 400,
                     "validation_error")
        assert_error(patch_promo(client, tok, oid, g, gp, {"code": "NEW-CODE"}), 400, "validation_error")
        assert_error(patch_promo(client, tok, oid, g, gp, {"max_redemptions": 0}), 400, "validation_error")
        assert_error(post_promo(client, tok, oid, eid, code="taken-code", discount_type="bogus"), 400,
                     "validation_error")
        assert_error(post_promo(client, tok, oid, eid, code="taken-code", ticket_type_ids=[t.tt2["id"]]), 400,
                     "validation_error")
        assert_error(patch_promo(client, tok, oid, eid, pid, {"max_redemptions": 1, "code": "X-CODE"}), 400,
                     "validation_error")
        assert_error(patch_promo(client, tok, oid, eid, pid, {"max_redemptions": 0}), 400, "validation_error")
        assert_error(patch_promo(client, tok, oid, eid, pid, {"max_redemptions": 1, "active": "no"}), 400,
                     "validation_error")
    # Order route: other 400s, then invalid_promo_code, before sold_out / sales_closed / promo 409s.
    s2 = t.s_tok  # staff, as a buyer, has not used TAKEN-CODE
    assert_error(post_promo_order(client, s2, eid, lines((t.tt2, 1)), code="NOPE-NOPE"), 400, "validation_error")
    assert_error(post_promo_order(client, s2, eid, lines((t.tt, 1)), code=["TAKEN-CODE"]), 400,
                 "validation_error")
    assert_error(post_promo_order(client, s2, eid, lines((t.tt, 1)), code="TAKEN-CODE", key=b"caf\xc3\xa9"), 400,
                 "validation_error")
    assert_error(post_promo_order(client, s2, eid, lines((t.scarce, 1)), code="NOPE-NOPE"), 400,
                 "invalid_promo_code")
    assert_error(post_promo_order(client, s2, eid, lines((t.scarce, 1)), code="SECOND-EVENT"), 400,
                 "invalid_promo_code")

    # 5. 409 last.
    for tok in (o_tok, s_tok):
        assert_error(post_promo(client, tok, oid, t.gone["id"], body=_valid_body()), 409, "event_cancelled")
        assert_error(post_promo(client, tok, oid, t.gone["id"], code="gone-code"), 409, "event_cancelled")
        assert_error(patch_promo(client, tok, oid, t.gone["id"], t.g_promo["id"], {"active": False}), 409,
                     "event_cancelled")
        assert_error(post_promo(client, tok, oid, eid, code="Taken-Code"), 409, "promo_code_taken")
        assert_error(patch_promo(client, tok, oid, eid, pid, {"max_redemptions": 1}), 409,
                     "max_redemptions_below_used")
    assert_error(post_promo_order(client, s2, eid, lines((t.scarce, 1)), code="TAKEN-CODE"), 409, "sold_out")
    assert_error(post_promo_order(client, b_tok, eid, lines((t.scarce, 1)), code="TAKEN-CODE"), 409, "sold_out")
    assert_error(post_promo_order(client, b_tok, eid, lines((t.tt, 1)), code="TAKEN-CODE"), 409,
                 "promo_code_already_used")
    assert_error(post_promo_order(client, s2, eid, lines((t.tt, 1)), code="TAKEN-CODE"), 409,
                 "promo_code_exhausted")
    # The list still works on a cancelled event.
    assert [p["code"] for p in list_promos(client, s_tok, oid, t.gone["id"])] == ["GONE-CODE"]
    # And the same requests from someone further up the order get the earlier code.
    assert_error(patch_promo(client, x_tok, oid, eid, pid, {"max_redemptions": 1}), 404, "not_found")
    assert_error(patch_promo(client, None, oid, eid, pid, {"max_redemptions": 1}), 401, "unauthenticated")
    assert_error(post_promo(client, None, oid, t.gone["id"]), 401, "unauthenticated")

    # None of the failing requests changed anything.
    assert t.snapshot(client) == before


# --------------------------------------------------------------------------
# R6
# --------------------------------------------------------------------------

def test_cross_tenant_404_matrix_promo(client):
    t = PromoTenant(client)
    oid, bid, eid, pid = t.oid, t.bid, t.eid, t.promo["id"]
    o_tok, s_tok, x_tok, xs_tok = t.o_tok, t.s_tok, t.x_tok, t.xs_tok
    ev_b, pid_b = t.ev_b["id"], t.promo_b["id"]
    before = t.snapshot(client)

    unknown_list = client.get(promo_url(random_id(), random_id()), headers=auth(x_tok))
    unknown_create = post_promo(client, x_tok, random_id(), random_id(), body=_valid_body())
    unknown_patch = patch_promo(client, x_tok, random_id(), random_id(), random_id(), {"active": False})
    for r in (unknown_list, unknown_create, unknown_patch):
        assert_error(r, 404, "not_found")

    # 1. Org B's owner and staff on org A's real resources with valid input: 404, same as unknown.
    for tok in (x_tok, xs_tok):
        for e in (eid, t.draft["id"], t.gone["id"]):
            r = client.get(promo_url(oid, e), headers=auth(tok))
            assert_error(r, 404, "not_found")
            assert r.json() == unknown_list.json()
            r = post_promo(client, tok, oid, e, body=_valid_body())
            assert_error(r, 404, "not_found")
            assert r.json() == unknown_create.json()
        r = patch_promo(client, tok, oid, eid, pid, {"active": False})
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_patch.json()

    # 2. Parent scoping: ids of one org under the other org's path, and promos under the wrong event.
    scoped = [
        lambda: client.get(promo_url(bid, eid), headers=auth(x_tok)),
        lambda: post_promo(client, x_tok, bid, eid, body=_valid_body()),
        lambda: patch_promo(client, x_tok, bid, eid, pid, {"active": False}),
        lambda: patch_promo(client, x_tok, bid, ev_b, pid, {"active": False}),          # A's promo, B's event
        lambda: client.get(promo_url(oid, ev_b), headers=auth(o_tok)),
        lambda: client.get(promo_url(oid, ev_b), headers=auth(s_tok)),
        lambda: post_promo(client, o_tok, oid, ev_b, body=_valid_body()),
        lambda: patch_promo(client, o_tok, oid, ev_b, pid_b, {"active": False}),
        lambda: patch_promo(client, o_tok, oid, eid, pid_b, {"active": False}),          # B's promo, A's event
        lambda: patch_promo(client, s_tok, oid, eid, pid_b, {"active": False}),
        lambda: patch_promo(client, o_tok, oid, t.ev2["id"], pid, {"active": False}),   # same org, other event
        lambda: patch_promo(client, x_tok, bid, ev_b, random_id(), {"active": False}),
    ]
    for call in scoped:
        assert_error(call(), 404, "not_found")

    # A ticket type of another tenant (or another event) in ticket_type_ids: 400.
    assert_error(post_promo(client, o_tok, oid, eid, ticket_type_ids=[t.tt_b["id"]]), 400, "validation_error")
    assert_error(post_promo(client, x_tok, bid, ev_b, ticket_type_ids=[t.tt["id"]]), 400, "validation_error")

    # 3. A code of one tenant is unknown at the other tenant's event, with the same message.
    _, c_tok = register_user(client)
    unknown = post_promo_order(client, c_tok, ev_b, lines((t.tt_b, 1)), code="NEVER-MADE")
    msg = assert_error(unknown, 400, "invalid_promo_code")
    for e, tt, code in ((ev_b, t.tt_b, "TAKEN-CODE"), (ev_b, t.tt_b, "second-event"),
                        (eid, t.tt, "BRAVO-ONLY"), (eid, t.tt, "bravo-only")):
        assert assert_error(post_promo_order(client, c_tok, e, lines((tt, 1)), code=code), 400,
                            "invalid_promo_code") == msg

    # 4. Each list holds only its own event's codes.
    assert [p["id"] for p in list_promos(client, x_tok, bid, ev_b)] == [pid_b]
    assert [p["id"] for p in list_promos(client, o_tok, oid, eid)] == [pid]
    assert [p["id"] for p in list_promos(client, s_tok, oid, t.ev2["id"])] == [t.promo2["id"]]

    # Nothing changed in either org.
    assert t.snapshot(client) == before


# --------------------------------------------------------------------------
# TA12 (PB2 extension)
# --------------------------------------------------------------------------

def test_team_invisible_404_matrix_promo(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    ev_s, (s_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1000, "quantity": 50}],
                               title="Sports live", team_id=t.sports["id"])
    ev_m, (m_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1000, "quantity": 50}],
                               title="Music live", team_id=t.music["id"])
    ev_n, (n_tt,) = sale_event(client, o_tok, oid, [{"price_cents": 1000, "quantity": 50}], title="No team")
    _, ottawa_lead = staff_in_teams(client, o_tok, oid, (t.ottawa, "lead"))
    ps = create_promo(client, o_tok, oid, ev_s["id"], code="SPORTS-CODE")
    pm = create_promo(client, o_tok, oid, ev_m["id"], code="MUSIC-CODE")
    es, sid = ev_s["id"], ps["id"]

    unknown_list = client.get(promo_url(oid, random_id()), headers=auth(o_tok)).json()
    unknown_create = post_promo(client, o_tok, oid, random_id()).json()
    unknown_patch = patch_promo(client, o_tok, oid, random_id(), random_id(), {"active": False}).json()

    def snapshot():
        return [list_promos(client, o_tok, oid, e) for e in (es, ev_m["id"], ev_n["id"])]

    before = snapshot()

    # Staff whose teams don't cover Sports: 404 on all three routes, even with bad input.
    for tok in (t.tok("mem_music"), t.tok("lead_music"), t.tok("mem_jazz"), ottawa_lead):
        r = client.get(promo_url(oid, es), headers=auth(tok))
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_list
        assert_error(client.get(promo_url(oid, es), params={"limit": 0}, headers=auth(tok)), 404, "not_found")
        r = post_promo(client, tok, oid, es, body=_valid_body())
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_create
        assert_error(post_promo(client, tok, oid, es, code="SPORTS-CODE"), 404, "not_found")
        assert_error(_send(client, "POST", promo_url(oid, es), token=tok, raw=BAD_JSON), 404, "not_found")
        r = patch_promo(client, tok, oid, es, sid, {"active": False})
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_patch
        assert_error(patch_promo(client, tok, oid, es, sid, {"code": "X"}), 404, "not_found")
        assert_error(patch_promo(client, tok, oid, es, sid, {"max_redemptions": 0}), 404, "not_found")
    # Access never flows upward: a Jazz member can't see the Music event's codes.
    assert_error(client.get(promo_url(oid, ev_m["id"]), headers=auth(t.tok("mem_jazz"))), 404, "not_found")
    assert_error(patch_promo(client, t.tok("mem_jazz"), oid, ev_m["id"], pm["id"], {"active": False}), 404,
                 "not_found")

    assert snapshot() == before

    # Staff who see Sports (no team, Toronto subtree, Sports member or lead): 2xx, never 403.
    for name in ("free", "mem_tor", "multi", "lead_sports", "lead_tor"):
        tok = t.tok(name)
        assert sid in {p["id"] for p in list_promos(client, tok, oid, es)}
        made = create_promo(client, tok, oid, es)
        r = patch_promo(client, tok, oid, es, made["id"], {"active": False})
        assert r.status_code == 200 and r.json()["promo_code"]["active"] is False, (name, r.text)
        r = patch_promo(client, tok, oid, es, sid, {"max_redemptions": 100})
        assert r.status_code == 200, (name, r.text)
    # Music staff on their own event and on a no-team event.
    for name in ("mem_music", "lead_music"):
        tok = t.tok(name)
        assert pm["id"] in {p["id"] for p in list_promos(client, tok, oid, ev_m["id"])}
        create_promo(client, tok, oid, ev_m["id"])
        create_promo(client, tok, oid, ev_n["id"])
        assert patch_promo(client, tok, oid, ev_m["id"], pm["id"], {"active": True}).status_code == 200

    # Buying with a code is not affected by teams: a Music member buys at the Sports event.
    r = post_promo_order(client, t.tok("mem_music"), es, lines((s_tt, 1)), code="sports-code")
    assert r.status_code == 201 and r.json()["order"]["promo_code"] == "SPORTS-CODE", r.text

    # Moving the event changes who sees its codes from the next request.
    r = client.patch(f"/api/orgs/{oid}/events/{es}", json={"team_id": t.ottawa["id"]}, headers=auth(o_tok))
    assert r.status_code == 200, r.text
    assert_error(client.get(promo_url(oid, es), headers=auth(t.tok("mem_tor"))), 404, "not_found")
    assert_error(patch_promo(client, t.tok("lead_sports"), oid, es, sid, {"active": False}), 404, "not_found")
    assert sid in {p["id"] for p in list_promos(client, ottawa_lead, oid, es)}
    assert patch_promo(client, ottawa_lead, oid, es, sid, {"active": True}).status_code == 200
    assert sid in {p["id"] for p in list_promos(client, t.tok("free"), oid, es)}
