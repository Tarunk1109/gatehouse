"""Addendum A (teams), contract: TA1-TA10, TA14-TA16.

Tree used by most tests (conftest.TeamOrg):

    Toronto > Music > Jazz
    Toronto > Sports
    Ottawa

Note (TA1/TA2): owners create child teams anywhere (rule 2, "owners keep full
access to everything"); the spec only names leads for child teams.
Note (TA2/TA4/TA8/TA14): an id inside a body (parent_team_id, user_id, team_id)
that is malformed, unknown or from another org is 404, after shape validation
(DECISIONS 54).
Note (TA4): PATCH {} is 400 (DECISIONS 53); moving a team under its current parent
is a 200 no-op.
Note (TA5/TA6): team_cycle is checked before team_too_deep (DECISIONS 56).
Note (TA8): an unknown user_id with an invalid role is 404, not 400 (DECISIONS 59).
Note (TA9): "that subtree" is the union of the subtrees the lead leads (DECISIONS 58);
a lead may remove a user from a subtree team when the user still has a team
elsewhere in the org (the "last team" is the last team in the org, DECISIONS 60).
Note (TA16): sending team_id equal to the current value is a no-op that needs no
move right (DECISIONS 64).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import (
    DEFAULT_EVENT,
    FUTURE_EVENT,
    TEAM_ADD_KEYS,
    TeamOrg,
    add_member,
    add_team_member,
    assert_error,
    assert_event_shape,
    assert_json,
    assert_page,
    assert_team_member_shape,
    assert_team_shape,
    assert_tree_valid,
    assert_ts,
    assert_user_shape,
    auth,
    create_event,
    create_org,
    create_team,
    create_ticket_type,
    delete_team,
    list_team_members,
    list_teams,
    org_event_ids,
    owner_with_org,
    patch_team,
    post_team,
    post_team_member,
    publish,
    random_id,
    register_user,
    remove_team_member,
    sale_event,
    staff_in_teams,
    team_depths,
    team_member_roles,
    team_url,
    walk_pages,
)

BAD_JSON = b'{"name": nope'


def _raw(client, method, path, token, raw=BAD_JSON):
    return client.request(method, path, content=raw,
                          headers={**auth(token), "Content-Type": "application/json"})


def _parents(client, token, org_id) -> dict:
    return {t["id"]: t["parent_team_id"] for t in list_teams(client, token, org_id)}


def _event_url(org_id, event_id=None):
    return f"/api/orgs/{org_id}/events" + (f"/{event_id}" if event_id else "")


def _post_event(client, token, org_id, team=..., **overrides):
    body = {**DEFAULT_EVENT, **FUTURE_EVENT, **overrides}
    if team is not ...:
        body["team_id"] = team
    return client.post(_event_url(org_id), json=body, headers=auth(token))


def _patch_event(client, token, org_id, event_id, body):
    return client.patch(_event_url(org_id, event_id), json=body, headers=auth(token))


def _event_team(client, token, org_id, event_id):
    r = client.get(_event_url(org_id, event_id), headers=auth(token))
    assert r.status_code == 200, r.text
    return r.json()["event"]["team_id"]


# --------------------------------------------------------------------------
# TA1
# --------------------------------------------------------------------------

def test_team_create_root_owner_only(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    before = [x["id"] for x in list_teams(client, o_tok, oid)]
    assert before == [t.tor["id"], t.music["id"], t.jazz["id"], t.sports["id"], t.ottawa["id"]]

    # 201 {team} with id, org_id, name, parent_team_id (null), created_at.
    r = post_team(client, o_tok, oid, "Vancouver")
    assert r.status_code == 201, r.text
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == {"team"}, body
    van = body["team"]
    assert_team_shape(van, org_id=oid, name="Vancouver", parent=None)
    created = assert_ts(van["created_at"])
    assert abs(created - datetime.now(timezone.utc)) < timedelta(minutes=10)

    # An explicit null parent is a root too.
    r = post_team(client, o_tok, oid, "Montreal", parent=None)
    assert r.status_code == 201, r.text
    mtl = r.json()["team"]
    assert_team_shape(mtl, org_id=oid, name="Montreal", parent=None)

    # Names need not be unique (DECISIONS 52); 200 characters is the max.
    dup = create_team(client, o_tok, oid, "Vancouver")
    assert dup["id"] != van["id"]
    long_ = create_team(client, o_tok, oid, "x" * 200)
    assert long_["name"] == "x" * 200

    # An owner who belongs to a team still creates roots (rule 2).
    add_team_member(client, o_tok, oid, t.jazz["id"], t.owner["id"], "member")
    in_team = create_team(client, o_tok, oid, "Quebec")

    # Nobody else creates root teams: staff in no team, leads, members.
    for name in ("free", "lead_tor", "lead_music", "mem_music", "mem_jazz", "mem_tor", "lead_sports", "multi"):
        for parent in (..., None):
            assert_error(post_team(client, t.tok(name), oid, "Rogue", parent), 403, "forbidden")
    # A second owner can.
    o2, o2_tok = register_user(client)
    add_member(client, o_tok, oid, o2["email"], "owner")
    second = create_team(client, o2_tok, oid, "Halifax")

    # Outsider 404, no token 401.
    assert_error(post_team(client, t.x_tok, oid, "Rogue"), 404, "not_found")
    assert_error(post_team(client, None, oid, "Rogue"), 401, "unauthenticated")
    assert_error(post_team(client, o_tok, random_id(), "Rogue"), 404, "not_found")

    # Invalid bodies from the owner: 400 validation_error.
    for bad in ({}, {"name": ""}, {"name": "   "}, {"name": 5}, {"name": None}, {"name": "x" * 201},
                {"name": ["a"]}, {"name": "ok", "bogus": 1}, {"name": "ok", "parent_team_id": 5},
                {"name": "ok", "parent_team_id": ["x"]}, {"name": "ok", "parent_team_id": {}},
                {"parent_team_id": t.tor["id"]}, [], "x", 3):
        assert_error(post_team(client, o_tok, oid, body=bad), 400, "validation_error")
    assert_error(_raw(client, "POST", team_url(oid), o_tok), 400, "validation_error")

    expected = before + [van["id"], mtl["id"], dup["id"], long_["id"], in_team["id"], second["id"]]
    teams = list_teams(client, o_tok, oid)
    assert [x["id"] for x in teams] == expected
    for x in teams:
        assert_team_shape(x, org_id=oid)
    assert all(x["parent_team_id"] is None for x in teams[5:])


# --------------------------------------------------------------------------
# TA2
# --------------------------------------------------------------------------

def test_team_create_child_lead(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok

    # Lead of the parent.
    r = post_team(client, t.tok("lead_music"), oid, "Bebop", parent=t.music["id"])
    assert r.status_code == 201, r.text
    assert set(r.json().keys()) == {"team"}
    bebop = r.json()["team"]
    assert_team_shape(bebop, org_id=oid, name="Bebop", parent=t.music["id"])
    # Lead of an ancestor: Toronto's lead under Jazz (grandchild) and Sports (child),
    # Music's lead under Bebop (child of Music) and under Jazz.
    hard = create_team(client, t.tok("lead_tor"), oid, "Hard bop", t.jazz["id"])
    hockey = create_team(client, t.tok("lead_tor"), oid, "Hockey", t.sports["id"])
    cool = create_team(client, t.tok("lead_music"), oid, "Cool", bebop["id"])
    swing = create_team(client, t.tok("lead_music"), oid, "Swing", t.jazz["id"])
    # The owner creates children anywhere.
    owner_child = create_team(client, o_tok, oid, "Ottawa East", t.ottawa["id"])

    # Not allowed: up, sideways, member role, staff in no team.
    forbidden = [
        ("lead_music", t.tor), ("lead_music", t.sports), ("lead_music", t.ottawa), ("lead_music", hockey),
        ("lead_sports", t.music), ("lead_sports", t.jazz), ("lead_sports", t.tor), ("lead_sports", t.ottawa),
        ("lead_tor", t.ottawa), ("lead_tor", owner_child),
        ("mem_music", t.music), ("mem_music", t.jazz), ("mem_jazz", t.jazz),
        ("mem_tor", t.tor), ("mem_tor", t.music), ("multi", t.jazz), ("multi", t.sports),
        ("free", t.tor), ("free", t.music),
    ]
    for name, parent in forbidden:
        assert_error(post_team(client, t.tok(name), oid, "Rogue", parent=parent["id"]), 403, "forbidden")

    # Parent from another org, unknown or malformed: 404 for the owner and for leads.
    for tok in (o_tok, t.tok("lead_tor"), t.tok("lead_music")):
        for parent in (t.b_team["id"], random_id(), "not-a-team"):
            assert_error(post_team(client, tok, oid, "Rogue", parent=parent), 404, "not_found")
    # Org B's owner can't use org A's team as a parent in org B, and can't post into org A.
    assert_error(post_team(client, t.x_tok, t.org_b["id"], "Rogue", parent=t.tor["id"]), 404, "not_found")
    assert_error(post_team(client, t.x_tok, oid, "Rogue", parent=t.b_team["id"]), 404, "not_found")
    assert_error(post_team(client, t.x_tok, oid, "Rogue", parent=t.tor["id"]), 404, "not_found")
    assert_error(post_team(client, None, oid, "Rogue", parent=t.tor["id"]), 401, "unauthenticated")

    # A lead with a bad body under a team it may use: 400.
    for bad in ({"parent_team_id": t.music["id"]}, {"name": "", "parent_team_id": t.music["id"]},
                {"name": "x", "parent_team_id": t.music["id"], "extra": True}, {"name": "x", "parent_team_id": 7}):
        assert_error(post_team(client, t.tok("lead_music"), oid, body=bad), 400, "validation_error")

    parents = _parents(client, o_tok, oid)
    assert parents == {
        t.tor["id"]: None, t.music["id"]: t.tor["id"], t.jazz["id"]: t.music["id"],
        t.sports["id"]: t.tor["id"], t.ottawa["id"]: None, bebop["id"]: t.music["id"],
        hard["id"]: t.jazz["id"], hockey["id"]: t.sports["id"], cool["id"]: bebop["id"],
        swing["id"]: t.jazz["id"], owner_child["id"]: t.ottawa["id"],
    }
    # Creating a child doesn't make the creator a member of it.
    assert list_team_members(client, o_tok, oid, bebop["id"]) == []
    # Org B is untouched.
    assert [x["id"] for x in list_teams(client, t.x_tok, t.org_b["id"])] == [t.b_team["id"]]


# --------------------------------------------------------------------------
# TA3
# --------------------------------------------------------------------------

def test_team_lists(client):
    t = TeamOrg(client)
    oid = t.oid
    expected_ids = [t.tor["id"], t.music["id"], t.jazz["id"], t.sports["id"], t.ottawa["id"]]
    expected_parents = [None, t.tor["id"], t.music["id"], t.tor["id"], None]
    expected_names = ["Toronto", "Music", "Jazz", "Sports", "Ottawa"]
    expected_members = {
        t.tor["id"]: [(t.uid("lead_tor"), "lead"), (t.uid("mem_tor"), "member")],
        t.music["id"]: [(t.uid("lead_music"), "lead"), (t.uid("mem_music"), "member")],
        t.jazz["id"]: [(t.uid("mem_jazz"), "member"), (t.uid("multi"), "member")],
        t.sports["id"]: [(t.uid("lead_sports"), "lead"), (t.uid("multi"), "member")],
        t.ottawa["id"]: [],
    }

    # Every org member sees every team (not filtered by event visibility, DECISIONS 66).
    tokens = [t.o_tok] + [t.tok(n) for n in TeamOrg.STAFF]
    for tok in tokens:
        body = assert_page(client.get(team_url(oid), headers=auth(tok)))
        assert body["next_cursor"] is None
        items = body["items"]
        for item in items:
            assert_team_shape(item, org_id=oid)
        assert [i["id"] for i in items] == expected_ids
        assert [i["parent_team_id"] for i in items] == expected_parents
        assert [i["name"] for i in items] == expected_names

        for team_id, members in expected_members.items():
            page = assert_page(client.get(team_url(oid, team_id, "/members"), headers=auth(tok)))
            assert page["next_cursor"] is None
            for m in page["items"]:
                assert_team_member_shape(m)
            assert [(m["user"]["id"], m["role"]) for m in page["items"]] == members

    # The member's user object matches the org member list.
    org_members = {m["user"]["id"]: m["user"] for m in
                   assert_page(client.get(f"/api/orgs/{oid}/members", params={"limit": 100},
                                          headers=auth(t.o_tok)))["items"]}
    for m in list_team_members(client, t.o_tok, oid, t.music["id"]):
        assert m["user"] == org_members[m["user"]["id"]]
        assert_user_shape(m["user"])

    # limit=1 walks the team list one at a time, oldest first.
    pages = walk_pages(client, team_url(oid), headers=auth(t.tok("mem_jazz")), limit=1)
    assert [p["items"][0]["id"] for p in pages] == expected_ids
    assert [len(p["items"]) for p in pages] == [1] * 5
    pages = walk_pages(client, team_url(oid, t.sports["id"], "/members"), headers=auth(t.tok("free")), limit=1)
    assert [p["items"][0]["user"]["id"] for p in pages] == [t.uid("lead_sports"), t.uid("multi")]

    # Bad limit or cursor: 400.
    for path in (team_url(oid), team_url(oid, t.tor["id"], "/members")):
        for params in ({"limit": 0}, {"limit": -1}, {"limit": "abc"}, {"cursor": "bogus"}, {"cursor": "x" * 500}):
            assert_error(client.get(path, params=params, headers=auth(t.tok("mem_music"))), 400, "validation_error")

    # Outsider 404, no token 401, unknown or other-org team 404.
    for path in (team_url(oid), team_url(oid, t.tor["id"], "/members")):
        assert_error(client.get(path, headers=auth(t.x_tok)), 404, "not_found")
        assert_error(client.get(path), 401, "unauthenticated")
    for team_id in (random_id(), "not-a-team", t.b_team["id"]):
        assert_error(client.get(team_url(oid, team_id, "/members"), headers=auth(t.o_tok)), 404, "not_found")
    assert_error(client.get(team_url(t.org_b["id"], t.tor["id"], "/members"), headers=auth(t.x_tok)),
                 404, "not_found")
    assert_error(client.get(team_url(random_id()), headers=auth(t.o_tok)), 404, "not_found")

    # Org B's list shows only its own team; an org with no teams has an empty list.
    assert [x["id"] for x in list_teams(client, t.x_tok, t.org_b["id"])] == [t.b_team["id"]]
    _, f_tok, f_org = owner_with_org(client)
    assert assert_page(client.get(team_url(f_org["id"]), headers=auth(f_tok))) == {"items": [], "next_cursor": None}


# --------------------------------------------------------------------------
# TA4
# --------------------------------------------------------------------------

def test_team_patch_delete_owner_only(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok

    # Rename only.
    r = patch_team(client, o_tok, oid, t.music["id"], {"name": "Music & Arts"})
    assert r.status_code == 200, r.text
    assert_json(r)
    assert set(r.json().keys()) == {"team"}
    team = r.json()["team"]
    assert_team_shape(team, org_id=oid, name="Music & Arts", parent=t.tor["id"])
    assert team["id"] == t.music["id"] and team["created_at"] == t.music["created_at"]

    # Reparent only: Music (with Jazz below) under Ottawa. Name unchanged, Jazz follows.
    r = patch_team(client, o_tok, oid, t.music["id"], {"parent_team_id": t.ottawa["id"]})
    assert r.status_code == 200, r.text
    assert_team_shape(r.json()["team"], name="Music & Arts", parent=t.ottawa["id"])
    parents = _parents(client, o_tok, oid)
    assert parents[t.music["id"]] == t.ottawa["id"] and parents[t.jazz["id"]] == t.music["id"]

    # Both at once.
    r = patch_team(client, o_tok, oid, t.music["id"], {"name": "Music", "parent_team_id": t.tor["id"]})
    assert r.status_code == 200, r.text
    assert_team_shape(r.json()["team"], name="Music", parent=t.tor["id"])

    # null makes a root; same parent is a no-op.
    r = patch_team(client, o_tok, oid, t.sports["id"], {"parent_team_id": None})
    assert r.status_code == 200, r.text
    assert_team_shape(r.json()["team"], name="Sports", parent=None)
    r = patch_team(client, o_tok, oid, t.sports["id"], {"parent_team_id": t.tor["id"]})
    assert r.status_code == 200, r.text
    r = patch_team(client, o_tok, oid, t.jazz["id"], {"parent_team_id": t.music["id"]})
    assert r.status_code == 200, r.text
    assert_team_shape(r.json()["team"], name="Jazz", parent=t.music["id"])

    snapshot = list_teams(client, o_tok, oid)

    # Leads (of the team itself or of an ancestor), members, staff in no team: 403.
    for name in ("lead_tor", "lead_music", "mem_music", "mem_jazz", "mem_tor", "lead_sports", "multi", "free"):
        tok = t.tok(name)
        for team in (t.music, t.jazz, t.sports, t.ottawa):
            assert_error(patch_team(client, tok, oid, team["id"], {"name": "Hijacked"}), 403, "forbidden")
            assert_error(patch_team(client, tok, oid, team["id"], {"parent_team_id": None}), 403, "forbidden")
            assert_error(delete_team(client, tok, oid, team["id"]), 403, "forbidden")
    # Outsider 404, no token 401.
    for team in (t.music, t.ottawa):
        assert_error(patch_team(client, t.x_tok, oid, team["id"], {"name": "Hijacked"}), 404, "not_found")
        assert_error(delete_team(client, t.x_tok, oid, team["id"]), 404, "not_found")
        assert_error(patch_team(client, None, oid, team["id"], {"name": "Hijacked"}), 401, "unauthenticated")
        assert_error(delete_team(client, None, oid, team["id"]), 401, "unauthenticated")

    # Owner with an invalid body: 400.
    for bad in ({}, {"name": None}, {"name": ""}, {"name": "   "}, {"name": 5}, {"name": "x" * 201},
                {"parent_team_id": 5}, {"parent_team_id": []}, {"parent_team_id": True}, {"bogus": 1},
                {"name": "ok", "bogus": 1}, [], "x"):
        assert_error(patch_team(client, o_tok, oid, t.music["id"], bad), 400, "validation_error")
    assert_error(_raw(client, "PATCH", team_url(oid, t.music["id"]), o_tok), 400, "validation_error")
    # Parent from another org, unknown, malformed: 404.
    for parent in (t.b_team["id"], random_id(), "not-a-team"):
        assert_error(patch_team(client, o_tok, oid, t.music["id"], {"parent_team_id": parent}), 404, "not_found")
    # Unknown team: 404.
    for team_id in (random_id(), "nope", t.b_team["id"]):
        assert_error(patch_team(client, o_tok, oid, team_id, {"name": "x"}), 404, "not_found")
        assert_error(delete_team(client, o_tok, oid, team_id), 404, "not_found")

    assert list_teams(client, o_tok, oid) == snapshot

    # Owner deletes an empty team: 204 with no body, then it is gone everywhere.
    r = delete_team(client, o_tok, oid, t.ottawa["id"])
    assert r.status_code == 204, r.text
    assert r.content == b""
    assert [x["id"] for x in list_teams(client, o_tok, oid)] == [x["id"] for x in snapshot if x["id"] != t.ottawa["id"]]
    assert_error(client.get(team_url(oid, t.ottawa["id"], "/members"), headers=auth(o_tok)), 404, "not_found")
    assert_error(patch_team(client, o_tok, oid, t.ottawa["id"], {"name": "Back"}), 404, "not_found")
    assert_error(delete_team(client, o_tok, oid, t.ottawa["id"]), 404, "not_found")
    assert_error(post_team_member(client, o_tok, oid, t.ottawa["id"], t.uid("free")), 404, "not_found")
    assert_error(post_team(client, o_tok, oid, "Child", parent=t.ottawa["id"]), 404, "not_found")
    assert_error(patch_team(client, o_tok, oid, t.music["id"], {"parent_team_id": t.ottawa["id"]}), 404, "not_found")

    # A second owner may PATCH and DELETE too.
    o2, o2_tok = register_user(client)
    add_member(client, o_tok, oid, o2["email"], "owner")
    leaf = create_team(client, o_tok, oid, "Leaf", t.sports["id"])
    r = patch_team(client, o2_tok, oid, leaf["id"], {"name": "Leaf 2"})
    assert r.status_code == 200, r.text
    assert delete_team(client, o2_tok, oid, leaf["id"]).status_code == 204


# --------------------------------------------------------------------------
# TA5
# --------------------------------------------------------------------------

def test_team_depth_limit(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    chain = [create_team(client, o_tok, oid, "L1")]
    for i in range(2, 6):
        chain.append(create_team(client, o_tok, oid, f"L{i}", chain[-1]["id"]))
    depths = team_depths(list_teams(client, o_tok, oid))
    assert [depths[x["id"]] for x in chain] == [1, 2, 3, 4, 5]
    L1, L2, L3, L4, L5 = chain

    # Creating at level 6: 400 team_too_deep, for the owner and for a lead allowed there.
    assert_error(post_team(client, o_tok, oid, "L6", parent=L5["id"]), 400, "team_too_deep")
    _, lead_tok = staff_in_teams(client, o_tok, oid, (L1, "lead"))
    assert_error(post_team(client, lead_tok, oid, "L6", parent=L5["id"]), 400, "team_too_deep")
    # Level 5 is fine.
    l5b = create_team(client, lead_tok, oid, "L5b", L4["id"])

    # Moving a 2-level subtree: under L3 its deepest team lands on 5 (ok); under L4 it would be 6.
    s1 = create_team(client, o_tok, oid, "S1")
    s2 = create_team(client, o_tok, oid, "S2", s1["id"])
    r = patch_team(client, o_tok, oid, s1["id"], {"parent_team_id": L3["id"]})
    assert r.status_code == 200, r.text
    depths = team_depths(list_teams(client, o_tok, oid))
    assert (depths[s1["id"]], depths[s2["id"]]) == (4, 5)
    before = list_teams(client, o_tok, oid)
    for parent in (L4, L5, l5b, s2):  # s2 is also a cycle; L4/L5/l5b are too deep
        r = patch_team(client, o_tok, oid, s1["id"], {"parent_team_id": parent["id"]})
        assert_error(r, 400, "team_cycle" if parent is s2 else "team_too_deep")
    # A rename in the same request is not applied either.
    assert_error(patch_team(client, o_tok, oid, s1["id"], {"name": "Renamed", "parent_team_id": L4["id"]}),
                 400, "team_too_deep")
    assert list_teams(client, o_tok, oid) == before

    r = patch_team(client, o_tok, oid, s1["id"], {"parent_team_id": None})
    assert r.status_code == 200, r.text

    # A single team: level 5 ok, level 6 not.
    x = create_team(client, o_tok, oid, "X")
    assert patch_team(client, o_tok, oid, x["id"], {"parent_team_id": L4["id"]}).status_code == 200
    assert_error(patch_team(client, o_tok, oid, x["id"], {"parent_team_id": L5["id"]}), 400, "team_too_deep")
    assert_error(patch_team(client, o_tok, oid, x["id"], {"parent_team_id": l5b["id"]}), 400, "team_too_deep")

    # Moving the middle of the chain (L2 with 4 levels below it) under S2 (level 2): L5 would be 6.
    assert_error(patch_team(client, o_tok, oid, L2["id"], {"parent_team_id": s2["id"]}), 400, "team_too_deep")
    # Under S1 (level 1) every team keeps its level: ok. Then back.
    assert patch_team(client, o_tok, oid, L2["id"], {"parent_team_id": s1["id"]}).status_code == 200
    depths = team_depths(list_teams(client, o_tok, oid))
    assert depths[L5["id"]] == 5 and depths[x["id"]] == 5 and depths[L2["id"]] == 2
    assert patch_team(client, o_tok, oid, L2["id"], {"parent_team_id": L1["id"]}).status_code == 200

    # A level-5 team: no-op move and rename are fine.
    assert patch_team(client, o_tok, oid, L5["id"], {"parent_team_id": L4["id"]}).status_code == 200
    r = patch_team(client, o_tok, oid, L5["id"], {"name": "Deepest"})
    assert r.status_code == 200, r.text
    assert_team_shape(r.json()["team"], name="Deepest", parent=L4["id"])

    depths = assert_tree_valid(list_teams(client, o_tok, oid))
    assert max(depths.values()) == 5


# --------------------------------------------------------------------------
# TA6
# --------------------------------------------------------------------------

def test_team_cycle(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    a = create_team(client, o_tok, oid, "A")
    b = create_team(client, o_tok, oid, "B", a["id"])
    c = create_team(client, o_tok, oid, "C", b["id"])
    d = create_team(client, o_tok, oid, "D", c["id"])
    e = create_team(client, o_tok, oid, "E", d["id"])
    other = create_team(client, o_tok, oid, "Other")
    before = list_teams(client, o_tok, oid)

    # Itself or any descendant: 400 team_cycle. A under E is also too deep, but cycle comes first.
    cases = [(a, a), (a, b), (a, c), (a, e), (b, b), (b, c), (b, e), (c, d), (d, e), (e, e), (other, other)]
    for team, parent in cases:
        assert_error(patch_team(client, o_tok, oid, team["id"], {"parent_team_id": parent["id"]}),
                     400, "team_cycle")
        assert_error(patch_team(client, o_tok, oid, team["id"], {"name": "Loop", "parent_team_id": parent["id"]}),
                     400, "team_cycle")

    # A lead of A (allowed to see it) still gets 403: owner-only beats 400.
    _, lead_tok = staff_in_teams(client, o_tok, oid, (a, "lead"))
    assert_error(patch_team(client, lead_tok, oid, a["id"], {"parent_team_id": c["id"]}), 403, "forbidden")

    assert list_teams(client, o_tok, oid) == before

    # Non-cycles still work: C to root, then A under C's old sibling... B under Other.
    assert patch_team(client, o_tok, oid, c["id"], {"parent_team_id": None}).status_code == 200
    assert patch_team(client, o_tok, oid, b["id"], {"parent_team_id": other["id"]}).status_code == 200
    # Now A has no children; A under B (B is no longer A's descendant) is fine.
    assert patch_team(client, o_tok, oid, a["id"], {"parent_team_id": b["id"]}).status_code == 200
    # And B under A is now a cycle.
    assert_error(patch_team(client, o_tok, oid, b["id"], {"parent_team_id": a["id"]}), 400, "team_cycle")
    assert _parents(client, o_tok, oid) == {
        a["id"]: b["id"], b["id"]: other["id"], c["id"]: None, d["id"]: c["id"], e["id"]: d["id"], other["id"]: None,
    }
    assert_tree_valid(list_teams(client, o_tok, oid))


# --------------------------------------------------------------------------
# TA7
# --------------------------------------------------------------------------

def test_team_delete_rules(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok

    # Child teams: 409 team_not_empty. Non-owners get 403 first, outsiders 404, no token 401.
    for team in (t.tor, t.music):
        assert_error(delete_team(client, o_tok, oid, team["id"]), 409, "team_not_empty")
        assert_error(delete_team(client, t.tok("lead_tor"), oid, team["id"]), 403, "forbidden")
        assert_error(delete_team(client, t.x_tok, oid, team["id"]), 404, "not_found")
        assert_error(delete_team(client, None, oid, team["id"]), 401, "unauthenticated")

    # Events: a draft (Ottawa) or a published one (Sports) blocks deletion.
    ev_ottawa = create_event(client, o_tok, oid, title="Ottawa draft", team_id=t.ottawa["id"])
    ev_sports, _ = sale_event(client, o_tok, oid, title="Sports game", team_id=t.sports["id"])
    ev_tor = create_event(client, o_tok, oid, title="Toronto gala", team_id=t.tor["id"])
    for team in (t.ottawa, t.sports):
        assert_error(delete_team(client, o_tok, oid, team["id"]), 409, "team_not_empty")
        assert_error(delete_team(client, t.tok("free"), oid, team["id"]), 403, "forbidden")
    assert ev_ottawa["team_id"] == t.ottawa["id"] and ev_sports["team_id"] == t.sports["id"]

    # Once the event moves off the team, the team can go.
    r = client.patch(f"/api/orgs/{oid}/events/{ev_ottawa['id']}", json={"team_id": None}, headers=auth(o_tok))
    assert r.status_code == 200, r.text
    assert delete_team(client, o_tok, oid, t.ottawa["id"]).status_code == 204

    # Deleting a team removes its memberships. mem_jazz is only in Jazz; multi is in Jazz and Sports.
    mj, multi = t.tok("mem_jazz"), t.tok("multi")
    assert_error(client.get(f"/api/orgs/{oid}/events/{ev_tor['id']}", headers=auth(mj)), 404, "not_found")
    assert_error(client.get(f"/api/orgs/{oid}/events/{ev_sports['id']}", headers=auth(mj)), 404, "not_found")
    r = delete_team(client, o_tok, oid, t.jazz["id"])
    assert r.status_code == 204, r.text
    assert_error(client.get(team_url(oid, t.jazz["id"], "/members"), headers=auth(o_tok)), 404, "not_found")
    assert_error(remove_team_member(client, o_tok, oid, t.jazz["id"], t.uid("mem_jazz")), 404, "not_found")
    assert_error(post_team_member(client, o_tok, oid, t.jazz["id"], t.uid("mem_jazz")), 404, "not_found")
    # multi keeps Sports; mem_jazz is in no team now and sees every event (rule 3).
    assert team_member_roles(client, o_tok, oid, t.sports["id"]) == {
        t.uid("lead_sports"): "lead", t.uid("multi"): "member"}
    assert client.get(f"/api/orgs/{oid}/events/{ev_tor['id']}", headers=auth(mj)).status_code == 200
    assert client.get(f"/api/orgs/{oid}/events/{ev_sports['id']}", headers=auth(mj)).status_code == 200
    assert_error(client.get(f"/api/orgs/{oid}/events/{ev_tor['id']}", headers=auth(multi)), 404, "not_found")
    assert client.get(f"/api/orgs/{oid}/events/{ev_sports['id']}", headers=auth(multi)).status_code == 200

    # Music lost its only child and has no events: deletable, and its members go back to no team.
    lm = t.tok("lead_music")
    assert_error(client.get(f"/api/orgs/{oid}/events/{ev_sports['id']}", headers=auth(lm)), 404, "not_found")
    assert delete_team(client, o_tok, oid, t.music["id"]).status_code == 204
    assert client.get(f"/api/orgs/{oid}/events/{ev_sports['id']}", headers=auth(lm)).status_code == 200

    # Toronto still has Sports and an event.
    assert_error(delete_team(client, o_tok, oid, t.tor["id"]), 409, "team_not_empty")
    assert patch_team(client, o_tok, oid, t.sports["id"], {"parent_team_id": None}).status_code == 200
    assert_error(delete_team(client, o_tok, oid, t.tor["id"]), 409, "team_not_empty")  # the event remains
    r = client.patch(f"/api/orgs/{oid}/events/{ev_tor['id']}", json={"team_id": None}, headers=auth(o_tok))
    assert r.status_code == 200, r.text
    assert delete_team(client, o_tok, oid, t.tor["id"]).status_code == 204

    assert _parents(client, o_tok, oid) == {t.sports["id"]: None}
    assert_error(delete_team(client, o_tok, oid, t.sports["id"]), 409, "team_not_empty")


# --------------------------------------------------------------------------
# TA8
# --------------------------------------------------------------------------

def test_team_member_add_remove(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    target, _ = staff_in_teams(client, o_tok, oid)
    target2, _ = staff_in_teams(client, o_tok, oid)
    target3, _ = staff_in_teams(client, o_tok, oid)
    ottawa = t.ottawa["id"]

    # 201 {team_id, user, role}.
    r = post_team_member(client, o_tok, oid, ottawa, target["id"], "member")
    assert r.status_code == 201, r.text
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == TEAM_ADD_KEYS, body
    assert body["team_id"] == ottawa and body["role"] == "member"
    assert_user_shape(body["user"], email=target["email"], name=target["name"])
    assert body["user"]["id"] == target["id"]
    body2 = add_team_member(client, o_tok, oid, ottawa, target2["id"], "lead")
    assert set(body2.keys()) == TEAM_ADD_KEYS and body2["role"] == "lead" and body2["user"]["id"] == target2["id"]
    # The owner may join a team; owners of other roles in the org too.
    body3 = add_team_member(client, o_tok, oid, ottawa, t.owner["id"], "member")
    assert body3["user"]["id"] == t.owner["id"]

    members = list_team_members(client, o_tok, oid, ottawa)
    for m in members:
        assert_team_member_shape(m)
    assert [(m["user"]["id"], m["role"]) for m in members] == [
        (target["id"], "member"), (target2["id"], "lead"), (t.owner["id"], "member")]

    # Not an org member (registered user, other org's owner, unknown, malformed): 404, any role,
    # even with an invalid role (DECISIONS 59).
    stranger, _ = register_user(client)
    for uid in (stranger["id"], t.outsider["id"], random_id(), "not-a-user"):
        for role in ("member", "lead", "boss"):
            assert_error(post_team_member(client, o_tok, oid, ottawa, uid, role), 404, "not_found")

    # Already in the team: 409 already_member whatever the role; the role doesn't change.
    for uid in (target["id"], target2["id"], t.owner["id"]):
        for role in ("member", "lead"):
            assert_error(post_team_member(client, o_tok, oid, ottawa, uid, role), 409, "already_member")
    # 400 before 409.
    assert_error(post_team_member(client, o_tok, oid, ottawa, target["id"], "boss"), 400, "validation_error")
    assert team_member_roles(client, o_tok, oid, ottawa) == {
        target["id"]: "member", target2["id"]: "lead", t.owner["id"]: "member"}

    # Invalid bodies (for a real org member who is not in the team yet): 400.
    url = team_url(oid, ottawa, "/members")
    for bad in ({}, {"user_id": target3["id"]}, {"role": "member"}, {"user_id": 5, "role": "member"},
                {"user_id": None, "role": "member"}, {"user_id": target3["id"], "role": "owner"},
                {"user_id": target3["id"], "role": "staff"}, {"user_id": target3["id"], "role": "LEAD"},
                {"user_id": target3["id"], "role": None}, {"user_id": target3["id"], "role": 1},
                {"user_id": target3["id"], "role": "member", "extra": 1}, [], "x"):
        assert_error(client.post(url, json=bad, headers=auth(o_tok)), 400, "validation_error")
    assert_error(_raw(client, "POST", url, o_tok), 400, "validation_error")
    assert target3["id"] not in team_member_roles(client, o_tok, oid, ottawa)

    # Unknown team, other org's team: 404.
    for team_id in (random_id(), "nope", t.b_team["id"]):
        assert_error(post_team_member(client, o_tok, oid, team_id, target3["id"]), 404, "not_found")
        assert_error(remove_team_member(client, o_tok, oid, team_id, target["id"]), 404, "not_found")

    # Remove: 204 and gone; again 404. Not in the team (org member, stranger, unknown, malformed): 404.
    r = remove_team_member(client, o_tok, oid, ottawa, target["id"])
    assert r.status_code == 204, r.text
    assert r.content == b""
    assert target["id"] not in team_member_roles(client, o_tok, oid, ottawa)
    assert_error(remove_team_member(client, o_tok, oid, ottawa, target["id"]), 404, "not_found")
    for uid in (target3["id"], t.uid("mem_music"), stranger["id"], random_id(), "not-a-user"):
        assert_error(remove_team_member(client, o_tok, oid, ottawa, uid), 404, "not_found")
    # A member of a different team, removed through this team's path: 404, and still in that team.
    assert_error(remove_team_member(client, o_tok, oid, ottawa, t.uid("lead_music")), 404, "not_found")
    assert t.uid("lead_music") in team_member_roles(client, o_tok, oid, t.music["id"])

    # The owner leaves; the removed user can rejoin with the other role.
    assert remove_team_member(client, o_tok, oid, ottawa, t.owner["id"]).status_code == 204
    again = add_team_member(client, o_tok, oid, ottawa, target["id"], "lead")
    assert again["role"] == "lead"
    assert [(m["user"]["id"], m["role"]) for m in list_team_members(client, o_tok, oid, ottawa)] == [
        (target2["id"], "lead"), (target["id"], "lead")]

    # One user in several teams, one role in each.
    add_team_member(client, o_tok, oid, t.sports["id"], target["id"], "member")
    add_team_member(client, o_tok, oid, t.jazz["id"], target["id"], "lead")
    assert team_member_roles(client, o_tok, oid, t.sports["id"])[target["id"]] == "member"
    assert team_member_roles(client, o_tok, oid, t.jazz["id"])[target["id"]] == "lead"
    assert team_member_roles(client, o_tok, oid, ottawa)[target["id"]] == "lead"


# --------------------------------------------------------------------------
# TA9
# --------------------------------------------------------------------------

def test_team_lead_member_limits(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    tor, music, jazz, sports, ottawa = (x["id"] for x in (t.tor, t.music, t.jazz, t.sports, t.ottawa))
    ott, _ = staff_in_teams(client, o_tok, oid, (t.ottawa, "member"))
    spo, _ = staff_in_teams(client, o_tok, oid, (t.sports, "member"))
    both, _ = staff_in_teams(client, o_tok, oid, (t.jazz, "member"), (t.ottawa, "member"))
    free2, _ = staff_in_teams(client, o_tok, oid)
    lx, lx_tok = staff_in_teams(client, o_tok, oid, (t.sports, "lead"), (t.ottawa, "lead"))
    stranger, _ = register_user(client)
    LT, LM = t.tok("lead_tor"), t.tok("lead_music")
    a, c = t.uid("mem_music"), t.uid("mem_jazz")

    def add(tok, team, uid, role="member"):
        return post_team_member(client, tok, oid, team, uid, role)

    def rm(tok, team, uid):
        return remove_team_member(client, tok, oid, team, uid)

    # Lead of Toronto: any team in its subtree, users already in a team of that subtree.
    r = add(LT, sports, a)
    assert r.status_code == 201, r.text
    assert r.json()["team_id"] == sports and r.json()["role"] == "member"
    r = add(LT, jazz, spo["id"], "lead")
    assert r.status_code == 201 and r.json()["role"] == "lead", r.text
    assert add(LT, sports, both["id"]).status_code == 201  # both is in Jazz (subtree) and Ottawa
    # First team, or only in teams outside the subtree: 403 (lead limits before role, DECISIONS 59).
    assert_error(add(LT, music, t.uid("free")), 403, "forbidden")
    assert_error(add(LT, music, t.uid("free"), "lead"), 403, "forbidden")
    assert_error(add(LT, music, t.uid("free"), "boss"), 403, "forbidden")
    assert_error(add(LT, music, ott["id"]), 403, "forbidden")
    # Team outside the subtree: 403.
    assert_error(add(LT, ottawa, a), 403, "forbidden")
    assert_error(add(LT, ottawa, both["id"]), 403, "forbidden")
    # Not an org member: 404. Already there: 409.
    assert_error(add(LT, music, stranger["id"]), 404, "not_found")
    assert_error(add(LT, sports, a, "lead"), 409, "already_member")

    # Lead of Toronto removing.
    assert rm(LT, sports, a).status_code == 204          # a still in Music
    assert_error(rm(LT, music, a), 403, "forbidden")     # now a's last team
    assert rm(LT, jazz, both["id"]).status_code == 204   # still in Sports and Ottawa
    assert rm(LT, sports, both["id"]).status_code == 204  # still in Ottawa (outside the subtree)
    assert_error(rm(LT, ottawa, ott["id"]), 403, "forbidden")  # team outside the subtree
    assert_error(rm(LT, music, t.uid("free")), 404, "not_found")  # not in that team
    # A lead removing itself: fine while it has another team, 403 for its last one.
    assert add(LT, music, t.uid("lead_tor")).status_code == 201
    assert rm(LT, music, t.uid("lead_tor")).status_code == 204
    assert_error(rm(LT, tor, t.uid("lead_tor")), 403, "forbidden")

    # Lead of Music: only Music and Jazz.
    assert add(LM, music, c).status_code == 201                     # c is in Jazz
    assert_error(add(LM, music, t.uid("lead_sports")), 403, "forbidden")  # only in Sports
    assert_error(add(LM, sports, a), 403, "forbidden")              # sideways
    assert_error(add(LM, tor, a), 403, "forbidden")                 # upward
    assert rm(LM, jazz, c).status_code == 204                       # c still in Music
    assert_error(rm(LM, music, c), 403, "forbidden")                # c's last team
    assert_error(rm(LM, sports, t.uid("lead_sports")), 403, "forbidden")
    assert_error(rm(LM, tor, t.uid("mem_tor")), 403, "forbidden")
    assert_error(rm(LM, music, t.uid("lead_music")), 403, "forbidden")  # itself, last team

    # Members and staff in no team can't manage team members at all.
    assert_error(add(t.tok("mem_music"), music, t.uid("mem_tor")), 403, "forbidden")
    assert_error(rm(t.tok("mem_music"), music, c), 403, "forbidden")
    assert_error(add(t.tok("multi"), jazz, a), 403, "forbidden")
    assert_error(add(t.tok("mem_tor"), music, spo["id"]), 403, "forbidden")
    assert_error(add(t.tok("free"), music, t.uid("mem_tor")), 403, "forbidden")
    assert_error(rm(t.tok("free"), music, c), 403, "forbidden")
    # Outsider: 404.
    assert_error(add(t.x_tok, music, c), 404, "not_found")
    assert_error(rm(t.x_tok, music, c), 404, "not_found")

    # A lead of two separate roots: a user from one may be added to the other (DECISIONS 58).
    assert add(lx_tok, sports, ott["id"]).status_code == 201

    # The owner does both: first team, and last team.
    assert add(o_tok, music, t.uid("free")).status_code == 201
    assert rm(o_tok, music, a).status_code == 204
    assert add(o_tok, ottawa, free2["id"]).status_code == 201
    assert rm(o_tok, ottawa, free2["id"]).status_code == 204

    roles = {team: team_member_roles(client, o_tok, oid, team) for team in (tor, music, jazz, sports, ottawa)}
    assert roles[tor] == {t.uid("lead_tor"): "lead", t.uid("mem_tor"): "member"}
    assert roles[music] == {t.uid("lead_music"): "lead", c: "member", t.uid("free"): "member"}
    assert roles[jazz] == {t.uid("multi"): "member", spo["id"]: "lead"}
    assert roles[sports] == {t.uid("lead_sports"): "lead", t.uid("multi"): "member", spo["id"]: "member",
                             lx["id"]: "lead", ott["id"]: "member"}
    assert roles[ottawa] == {ott["id"]: "member", both["id"]: "member", lx["id"]: "lead"}


# --------------------------------------------------------------------------
# TA10
# --------------------------------------------------------------------------

def test_team_membership_lifecycle(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    e_none = create_event(client, o_tok, oid, title="No team")
    e_tor = create_event(client, o_tok, oid, title="Toronto", team_id=t.tor["id"])
    e_music = create_event(client, o_tok, oid, title="Music", team_id=t.music["id"])
    e_jazz = create_event(client, o_tok, oid, title="Jazz", team_id=t.jazz["id"])
    e_sports = create_event(client, o_tok, oid, title="Sports", team_id=t.sports["id"])
    all_ids = [e["id"] for e in (e_none, e_tor, e_music, e_jazz, e_sports)]
    mm = t.tok("mem_music")

    assert org_event_ids(client, mm, oid) == [e_none["id"], e_music["id"], e_jazz["id"]]
    assert_error(client.get(f"/api/orgs/{oid}/events/{e_sports['id']}", headers=auth(mm)), 404, "not_found")

    # The owner removes mem_music's last team: they see and manage every event again (rule 3).
    assert remove_team_member(client, o_tok, oid, t.music["id"], t.uid("mem_music")).status_code == 204
    assert org_event_ids(client, mm, oid) == all_ids
    for ev in (e_tor, e_sports):
        assert client.get(f"/api/orgs/{oid}/events/{ev['id']}", headers=auth(mm)).status_code == 200
    r = client.patch(f"/api/orgs/{oid}/events/{e_sports['id']}", json={"title": "Renamed"}, headers=auth(mm))
    assert r.status_code == 200, r.text

    # Removing a user from the org removes every team membership.
    add_team_member(client, o_tok, oid, t.ottawa["id"], t.uid("multi"), "lead")
    for team in (t.jazz, t.sports, t.ottawa):
        assert t.uid("multi") in team_member_roles(client, o_tok, oid, team["id"])
    r = client.delete(f"/api/orgs/{oid}/members/{t.uid('multi')}", headers=auth(o_tok))
    assert r.status_code == 204, r.text
    for team in (t.jazz, t.sports, t.ottawa):
        assert t.uid("multi") not in team_member_roles(client, o_tok, oid, team["id"])
        assert_error(remove_team_member(client, o_tok, oid, team["id"], t.uid("multi")), 404, "not_found")
    # They lose all access, and can't be added to a team while outside the org.
    assert_error(client.get(f"/api/orgs/{oid}/events", headers=auth(t.tok("multi"))), 404, "not_found")
    assert_error(client.get(team_url(oid), headers=auth(t.tok("multi"))), 404, "not_found")
    assert_error(post_team_member(client, o_tok, oid, t.jazz["id"], t.uid("multi")), 404, "not_found")

    # Back in the org they are in no team: every event, and a lead can't add them (first team).
    add_member(client, o_tok, oid, t.multi[0]["email"], "staff")
    assert org_event_ids(client, t.tok("multi"), oid) == all_ids
    for team in (t.jazz, t.sports, t.ottawa):
        assert t.uid("multi") not in team_member_roles(client, o_tok, oid, team["id"])
    assert_error(post_team_member(client, t.tok("lead_tor"), oid, t.music["id"], t.uid("multi")), 403, "forbidden")

    # A lead removed from the org disappears from its team, and its team keeps the other members.
    r = client.delete(f"/api/orgs/{oid}/members/{t.uid('lead_tor')}", headers=auth(o_tok))
    assert r.status_code == 204, r.text
    assert team_member_roles(client, o_tok, oid, t.tor["id"]) == {t.uid("mem_tor"): "member"}


# --------------------------------------------------------------------------
# TA14
# --------------------------------------------------------------------------

def test_event_team_id_field(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    music, sports = t.music["id"], t.sports["id"]

    # Create with a team, without one, and with an explicit null.
    r = _post_event(client, o_tok, oid, team=music, title="Music night")
    assert r.status_code == 201, r.text
    ev = r.json()["event"]
    assert_event_shape(ev, org_id=oid, status="draft")
    assert ev["team_id"] == music
    r = _post_event(client, o_tok, oid, title="No team")
    assert r.status_code == 201, r.text
    assert r.json()["event"]["team_id"] is None
    r = _post_event(client, o_tok, oid, team=None, title="Null team")
    assert r.status_code == 201, r.text
    null_ev = r.json()["event"]
    assert null_ev["team_id"] is None

    # Returned on every event object: detail, list, PATCH, publish, public list and detail.
    eid = ev["id"]
    d = client.get(_event_url(oid, eid), headers=auth(o_tok))
    assert d.status_code == 200 and d.json()["event"]["team_id"] == music
    assert_event_shape(d.json()["event"])
    listed = {e["id"]: e for e in assert_page(client.get(_event_url(oid), headers=auth(o_tok)))["items"]}
    assert listed[eid]["team_id"] == music and listed[null_ev["id"]]["team_id"] is None
    for e in listed.values():
        assert_event_shape(e)
    p = _patch_event(client, o_tok, oid, eid, {"title": "Music night 2"})
    assert p.status_code == 200 and p.json()["event"]["team_id"] == music, p.text
    create_ticket_type(client, o_tok, oid, eid)
    pub = publish(client, o_tok, oid, eid)
    assert pub["team_id"] == music
    assert_event_shape(pub, status="published")
    pd = client.get(f"/api/events/{eid}")
    assert pd.status_code == 200, pd.text
    assert_event_shape(pd.json()["event"])
    assert pd.json()["event"]["team_id"] == music
    plist = assert_page(client.get("/api/events", params={"org": t.org["slug"]}))["items"]
    assert [(e["id"], e["team_id"]) for e in plist] == [(eid, music)]
    for e in plist:
        assert_event_shape(e)

    # Update: to another team, to the same team (no-op), to no team.
    p = _patch_event(client, o_tok, oid, eid, {"team_id": sports})
    assert p.status_code == 200 and p.json()["event"]["team_id"] == sports, p.text
    assert p.json()["event"]["title"] == "Music night 2"
    p = _patch_event(client, o_tok, oid, eid, {"team_id": sports})
    assert p.status_code == 200 and p.json()["event"]["team_id"] == sports, p.text
    p = _patch_event(client, o_tok, oid, eid, {"team_id": None})
    assert p.status_code == 200 and p.json()["event"]["team_id"] is None, p.text
    assert client.get(f"/api/events/{eid}").json()["event"]["team_id"] is None
    p = _patch_event(client, o_tok, oid, eid, {"team_id": music, "title": "Back"})
    assert p.status_code == 200, p.text
    assert (p.json()["event"]["team_id"], p.json()["event"]["title"]) == (music, "Back")

    # A team of another org (also one the caller owns), unknown, malformed: 404 on create and update.
    c_org = create_org(client, o_tok)
    c_team = create_team(client, o_tok, c_org["id"], "Other org team")
    before = client.get(_event_url(oid, eid), headers=auth(o_tok)).json()
    count = len(org_event_ids(client, o_tok, oid))
    for bad in (t.b_team["id"], c_team["id"], random_id(), "not-a-team"):
        assert_error(_post_event(client, o_tok, oid, team=bad), 404, "not_found")
        assert_error(_patch_event(client, o_tok, oid, eid, {"team_id": bad}), 404, "not_found")
    # And Org A's team can't be used in org C.
    assert_error(_post_event(client, o_tok, c_org["id"], team=music), 404, "not_found")
    # Non-string team_id: 400.
    for bad in (5, True, [], {}, [music], 1.5):
        assert_error(_post_event(client, o_tok, oid, team=bad), 400, "validation_error")
        assert_error(_patch_event(client, o_tok, oid, eid, {"team_id": bad}), 400, "validation_error")
    assert client.get(_event_url(oid, eid), headers=auth(o_tok)).json() == before
    assert len(org_event_ids(client, o_tok, oid)) == count
    assert org_event_ids(client, o_tok, c_org["id"]) == []


# --------------------------------------------------------------------------
# TA15
# --------------------------------------------------------------------------

def test_event_team_create_perms(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    add_team_member(client, o_tok, oid, t.jazz["id"], t.owner["id"], "member")  # changes nothing for owners
    T = {"tor": t.tor["id"], "music": t.music["id"], "jazz": t.jazz["id"], "sports": t.sports["id"],
         "ottawa": t.ottawa["id"]}
    everything = set(T)
    allowed = {
        "mem_music": {"music", "jazz"},
        "lead_music": {"music", "jazz"},
        "mem_jazz": {"jazz"},
        "mem_tor": {"tor", "music", "jazz", "sports"},
        "lead_tor": {"tor", "music", "jazz", "sports"},
        "lead_sports": {"sports"},
        "multi": {"jazz", "sports"},
        "free": everything,
    }
    count = len(org_event_ids(client, o_tok, oid))
    created = 0

    for name, ok in list(allowed.items()) + [("__owner__", everything)]:
        tok = o_tok if name == "__owner__" else t.tok(name)
        # No team (omitted or null) is always allowed.
        for team in (..., None):
            r = _post_event(client, tok, oid, team=team, title=f"{name} none")
            assert r.status_code == 201, (name, r.text)
            assert r.json()["event"]["team_id"] is None
            created += 1
        for key, team_id in T.items():
            r = _post_event(client, tok, oid, team=team_id, title=f"{name} {key}")
            if key in ok:
                assert r.status_code == 201, (name, key, r.text)
                ev = r.json()["event"]
                assert ev["team_id"] == team_id
                assert_event_shape(ev, org_id=oid, status="draft")
                created += 1
                # The creator can see what it created.
                assert client.get(_event_url(oid, ev["id"]), headers=auth(tok)).status_code == 200
            else:
                assert_error(r, 403, "forbidden")
        # A team of another org or an unknown team: 404 for everyone.
        for bad in (t.b_team["id"], random_id()):
            assert_error(_post_event(client, tok, oid, team=bad), 404, "not_found")

    assert len(org_event_ids(client, o_tok, oid)) == count + created


# --------------------------------------------------------------------------
# TA16
# --------------------------------------------------------------------------

def test_event_team_move_perms(client):
    t = TeamOrg(client)
    oid, o_tok = t.oid, t.o_tok
    tor, music, jazz, sports, ottawa = (x["id"] for x in (t.tor, t.music, t.jazz, t.sports, t.ottawa))
    _, both_tok = staff_in_teams(client, o_tok, oid, (t.music, "lead"), (t.ottawa, "lead"))
    _, mix_tok = staff_in_teams(client, o_tok, oid, (t.music, "member"), (t.sports, "lead"))
    e_music = create_event(client, o_tok, oid, title="Music", team_id=music)
    e_none = create_event(client, o_tok, oid, title="No team")
    e_sports = create_event(client, o_tok, oid, title="Sports", team_id=sports)
    em, en = e_music["id"], e_none["id"]

    def move(tok, eid, team, extra=None):
        return _patch_event(client, tok, oid, eid, {"team_id": team, **(extra or {})})

    def ok(r, team):
        assert r.status_code == 200, r.text
        assert r.json()["event"]["team_id"] == team
        assert_event_shape(r.json()["event"])

    # The owner moves freely, including from and to no team.
    for team in (music, ottawa, jazz, None):
        ok(move(o_tok, en, team), team)

    # Lead of both the current and the new team.
    ok(move(t.tok("lead_tor"), em, sports), sports)   # Music -> Sports, both under Toronto
    assert_error(client.get(_event_url(oid, em), headers=auth(t.tok("mem_music"))), 404, "not_found")
    ok(move(t.tok("lead_tor"), em, music), music)
    assert client.get(_event_url(oid, em), headers=auth(t.tok("mem_music"))).status_code == 200
    ok(move(t.tok("lead_music"), em, jazz), jazz)     # within Music's subtree
    ok(move(t.tok("lead_music"), em, music), music)
    ok(move(both_tok, em, ottawa), ottawa)            # leads Music and Ottawa
    ok(move(both_tok, em, music), music)

    # Leads can't move to no team, nor to a team they don't lead, nor move an event they don't lead.
    assert_error(move(t.tok("lead_music"), em, None), 403, "forbidden")
    assert_error(move(t.tok("lead_tor"), em, None), 403, "forbidden")
    assert_error(move(t.tok("lead_music"), em, sports), 403, "forbidden")
    assert_error(move(t.tok("lead_music"), em, tor), 403, "forbidden")
    assert_error(move(t.tok("lead_music"), em, ottawa), 403, "forbidden")
    assert_error(move(mix_tok, em, sports), 403, "forbidden")          # sees it, leads only the new team
    assert_error(move(t.tok("lead_music"), en, music), 403, "forbidden")  # nobody leads a no-team event
    assert_error(move(t.tok("lead_tor"), en, tor), 403, "forbidden")
    assert_error(move(both_tok, en, ottawa), 403, "forbidden")
    # Plain staff who can see the event: 403.
    assert_error(move(t.tok("mem_music"), em, jazz), 403, "forbidden")
    assert_error(move(t.tok("mem_music"), em, None), 403, "forbidden")
    assert_error(move(t.tok("mem_tor"), em, sports), 403, "forbidden")
    assert_error(move(t.tok("free"), em, sports), 403, "forbidden")
    assert_error(move(t.tok("free"), en, music), 403, "forbidden")
    assert_error(move(t.tok("free"), e_sports["id"], None), 403, "forbidden")
    # Someone who can't see the event: 404.
    assert_error(move(t.tok("lead_sports"), em, sports), 404, "not_found")
    assert_error(move(t.tok("mem_jazz"), e_sports["id"], jazz), 404, "not_found")
    # Unknown or other-org target team: 404, for leads and the owner.
    for tok in (t.tok("lead_music"), o_tok):
        for bad in (t.b_team["id"], random_id(), "not-a-team"):
            assert_error(move(tok, em, bad), 404, "not_found")

    # Same value: a no-op that needs no move right.
    ok(move(t.tok("mem_music"), em, music), music)
    r = move(t.tok("mem_music"), em, music, {"title": "Renamed by member"})
    ok(r, music)
    assert r.json()["event"]["title"] == "Renamed by member"
    ok(move(t.tok("free"), en, None), None)
    ok(move(t.tok("lead_music"), em, music, {"description": "lead edit"}), music)

    # None of the refused moves changed anything.
    assert _event_team(client, o_tok, oid, em) == music
    assert _event_team(client, o_tok, oid, en) is None
    assert _event_team(client, o_tok, oid, e_sports["id"]) == sports
