"""Addendum A (teams) under concurrency: TA18.

Concurrent reparenting and creation must never produce a cycle or a team deeper
than level 5. Every burst gives each request its own warmed HTTP connection and
releases them together with a barrier. Each test checks the final tree through
GET /api/orgs/{o}/teams and ends with scripts/reconcile.sql (zero rows; it also
checks child.depth = parent.depth + 1, DECISIONS 71).

Note (TA18): when two requests conflict, the loser is told why: 400 team_cycle for
a cycle, 400 team_too_deep for depth (DECISIONS 56: cycle is checked first).
"""

from __future__ import annotations

import random
from collections import Counter

import httpx

from conftest import (
    assert_error,
    assert_team_shape,
    assert_tree_valid,
    create_team,
    list_teams,
    map_threads,
    new_client,
    owner_with_org,
    patch_team,
    post_team,
    reconcile_rows,
    run_parallel,
)


def _raise_nofile(want: int = 4096) -> None:
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft != resource.RLIM_INFINITY and soft < want:
            target = want if hard == resource.RLIM_INFINITY else min(want, hard)
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except Exception:
        pass


def _fire(calls) -> list:
    """Run each fn(client) on its own warmed client, all released at once.

    Returns a list (same order) of httpx.Response or the raised exception.
    """
    _raise_nofile()
    clients = [new_client(timeout=90.0) for _ in calls]
    try:
        map_threads(lambda c: c.get("/api/health"), clients, workers=32)

        def run(c, fn):
            try:
                return fn(c)
            except Exception as exc:  # reported by _assert_sane
                return exc

        return run_parallel(run, list(zip(clients, calls)))
    finally:
        for c in clients:
            c.close()


def _assert_sane(results, label: str) -> None:
    errors = [r for r in results if not isinstance(r, httpx.Response)]
    assert not errors, f"{label}: {len(errors)} requests raised, e.g. {errors[0]!r}"
    bad = [r for r in results if r.status_code >= 500]
    assert not bad, f"{label}: {len(bad)} 5xx responses, e.g. {bad[0].status_code} {bad[0].text[:300]}"


def _code(r: httpx.Response) -> str | None:
    if r.status_code < 400:
        return None
    return r.json()["error"]["code"]


# --------------------------------------------------------------------------
# TA18 (a): A under B and B under A at once
# --------------------------------------------------------------------------

N_PAIRS = 25   # 50 parallel requests per round
ROUNDS = 4
N_TRIPLES = 17  # 51 parallel requests


def test_team_tree_race(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    pairs = [(create_team(client, o_tok, oid, f"A{i}"), create_team(client, o_tok, oid, f"B{i}"))
             for i in range(N_PAIRS)]

    for rnd in range(ROUNDS):
        calls = []
        for a, b in pairs:
            calls.append(lambda c, a=a, b=b: patch_team(c, o_tok, oid, a["id"], {"parent_team_id": b["id"]}))
            calls.append(lambda c, a=a, b=b: patch_team(c, o_tok, oid, b["id"], {"parent_team_id": a["id"]}))
        results = _fire(calls)
        _assert_sane(results, f"round {rnd}")

        parents = {t["id"]: t["parent_team_id"] for t in list_teams(client, o_tok, oid)}
        children = []
        for i, (a, b) in enumerate(pairs):
            ra, rb = results[2 * i], results[2 * i + 1]
            got = sorted((ra.status_code, rb.status_code))
            assert got == [200, 400], (
                f"round {rnd} pair {i}: expected one 200 and one 400, got "
                f"{ra.status_code} {ra.text[:200]} / {rb.status_code} {rb.text[:200]}"
            )
            (win, child, parent), lose = ((ra, a, b), rb) if ra.status_code == 200 else ((rb, b, a), ra)
            assert_error(lose, 400, "team_cycle")
            assert_team_shape(win.json()["team"], org_id=oid, parent=parent["id"])
            # The tree agrees with the winner: child under parent, parent still a root.
            assert parents[child["id"]] == parent["id"], (rnd, i)
            assert parents[parent["id"]] is None, (rnd, i)
            children.append(child)
        assert_tree_valid(list_teams(client, o_tok, oid))

        # Reset: every pair back to two roots.
        reset = _fire([(lambda c, ch=ch: patch_team(c, o_tok, oid, ch["id"], {"parent_team_id": None}))
                       for ch in children])
        _assert_sane(reset, f"reset {rnd}")
        assert all(r.status_code == 200 for r in reset), Counter(r.status_code for r in reset)
        assert all(p is None for p in (t["parent_team_id"] for t in list_teams(client, o_tok, oid)))

    # Three-way: A under B, B under C, C under A at once. Any two can win, never all three.
    triples = [tuple(create_team(client, o_tok, oid, f"T{i}{x}") for x in "abc") for i in range(N_TRIPLES)]
    calls = []
    for a, b, c_ in triples:
        for child, parent in ((a, b), (b, c_), (c_, a)):
            calls.append(lambda c, ch=child, p=parent: patch_team(c, o_tok, oid, ch["id"], {"parent_team_id": p["id"]}))
    results = _fire(calls)
    _assert_sane(results, "triples")
    for i in range(N_TRIPLES):
        trio = results[3 * i: 3 * i + 3]
        codes = Counter(r.status_code for r in trio)
        assert codes == Counter({200: 2, 400: 1}), (i, [(r.status_code, r.text[:200]) for r in trio])
        assert_error(next(r for r in trio if r.status_code == 400), 400, "team_cycle")

    depths = assert_tree_valid(list_teams(client, o_tok, oid))
    for a, b, c_ in triples:
        assert sorted(depths[t["id"]] for t in (a, b, c_)) == [1, 2, 3]
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# TA18 (b): individually valid changes that together would exceed level 5
# --------------------------------------------------------------------------

N_SCENARIOS = 25  # 2 requests each: 50 parallel requests


def _chain(client, tok, oid, prefix, n, parent=None):
    out = []
    for i in range(n):
        out.append(create_team(client, tok, oid, f"{prefix}{i + 1}", out[-1]["id"] if out else parent))
    return out


def test_team_tree_race_depth(client):
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    scenarios = []
    for i in range(N_SCENARIOS):
        kind = i % 3
        if kind == 0:
            # Move a 2-level subtree under a level-3 team (deepest lands on 5)
            # vs create a child under the subtree's leaf (level 3).
            L = _chain(client, o_tok, oid, f"s{i}L", 3)
            S = _chain(client, o_tok, oid, f"s{i}S", 2)
            ops = [("move", S[0], L[2]), ("create", None, S[1])]
        elif kind == 1:
            # Move a 2-level subtree under a level-3 team vs move a single root under the subtree's leaf.
            L = _chain(client, o_tok, oid, f"s{i}L", 3)
            S = _chain(client, o_tok, oid, f"s{i}S", 2)
            T = create_team(client, o_tok, oid, f"s{i}T")
            ops = [("move", S[0], L[2]), ("move", T, S[1])]
        else:
            # Move a 3-level chain (L2..L4) under a level-2 team (its leaf lands on 5)
            # vs create a child under that leaf (level 5).
            L = _chain(client, o_tok, oid, f"s{i}L", 4)
            R = _chain(client, o_tok, oid, f"s{i}R", 2)
            ops = [("move", L[1], R[1]), ("create", None, L[3])]
        scenarios.append(ops)

    calls = []
    for ops in scenarios:
        for op, team, parent in ops:
            if op == "move":
                calls.append(lambda c, t=team, p=parent: patch_team(c, o_tok, oid, t["id"], {"parent_team_id": p["id"]}))
            else:
                calls.append(lambda c, p=parent: post_team(c, o_tok, oid, "racer", parent=p["id"]))
    results = _fire(calls)
    _assert_sane(results, "depth race")

    teams = list_teams(client, o_tok, oid)
    parents = {t["id"]: t["parent_team_id"] for t in teams}
    created = {}
    for i, ops in enumerate(scenarios):
        rs = results[2 * i: 2 * i + 2]
        ok = [r for r in rs if r.status_code in (200, 201)]
        bad = [r for r in rs if r.status_code not in (200, 201)]
        assert len(ok) == 1 and len(bad) == 1, (i, [(r.status_code, r.text[:200]) for r in rs])
        assert_error(bad[0], 400, "team_too_deep")
        for (op, team, parent), r in zip(ops, rs):
            won = r.status_code in (200, 201)
            if op == "move":
                assert r.status_code in (200, 400), r.text
                if won:
                    assert parents[team["id"]] == parent["id"]
                    assert_team_shape(r.json()["team"], parent=parent["id"])
                else:
                    assert parents[team["id"]] != parent["id"], (i, "a refused move was applied")
            else:
                assert r.status_code in (201, 400), r.text
                if won:
                    team_obj = r.json()["team"]
                    assert_team_shape(team_obj, org_id=oid, parent=parent["id"])
                    created[team_obj["id"]] = parent["id"]
    # Exactly the winning creates exist (no ghost team from a refused create).
    racers = {t["id"]: t["parent_team_id"] for t in teams if t["name"] == "racer"}
    assert racers == created

    depths = assert_tree_valid(teams)
    assert max(depths.values()) == 5
    assert reconcile_rows() == []


# --------------------------------------------------------------------------
# TA18 (c): a storm of random moves over one forest
# --------------------------------------------------------------------------

STORM_SEED = 1805
STORM_REQUESTS = 50


def test_team_tree_race_storm(client):
    rng = random.Random(STORM_SEED)
    _, o_tok, org = owner_with_org(client)
    oid = org["id"]
    forest = []
    for i, n in enumerate([1, 2, 3, 4, 5] * 2):  # 30 teams in chains of 1 to 5
        forest += _chain(client, o_tok, oid, f"c{i}-", n)
    forest += [create_team(client, o_tok, oid, f"single{i}") for i in range(STORM_REQUESTS - len(forest))]
    assert len(forest) == STORM_REQUESTS
    original = {t["id"]: t["parent_team_id"] for t in list_teams(client, o_tok, oid)}

    # Each team gets exactly one PATCH, to a random parent (another team, itself, or root).
    targets = []
    for t in forest:
        choice = rng.choice(forest + [None, None])
        targets.append(None if choice is None else choice["id"])
    results = _fire([
        (lambda c, t=t, p=p: patch_team(c, o_tok, oid, t["id"], {"parent_team_id": p}))
        for t, p in zip(forest, targets)
    ])
    _assert_sane(results, "storm")

    outcome = Counter()
    for r in results:
        assert r.status_code in (200, 400), (r.status_code, r.text[:300])
        if r.status_code == 400:
            assert _code(r) in ("team_cycle", "team_too_deep"), r.text[:300]
        outcome[_code(r) or "ok"] += 1

    teams = list_teams(client, o_tok, oid)
    final = {t["id"]: t["parent_team_id"] for t in teams}
    assert set(final) == set(original)
    for t, p, r in zip(forest, targets, results):
        expected = p if r.status_code == 200 else original[t["id"]]
        assert final[t["id"]] == expected, (STORM_SEED, t["name"], r.status_code, r.text[:200])
    assert_tree_valid(teams)
    assert outcome["ok"] >= 1, outcome
    assert reconcile_rows() == []
