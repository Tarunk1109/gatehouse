"""Final review regression: checkout re-checks max_per_order on the locked ticket type row.

A catalog edit that lowers max_per_order and raises the price commits while checkout waits on
the ticket type lock. Checkout must judge the order by the row it locked (the new limit), never
mix the old limit with the new price.
"""

from __future__ import annotations

import subprocess
import threading
import time

from conftest import (
    REPO_ROOT,
    assert_error,
    lines,
    new_client,
    owner_with_org,
    post_order,
    psql,
    public_remaining,
    reconcile_rows,
    register_user,
    sale_event,
    sql_literal,
)


def _waiting_on_ticket_type_lock() -> int:
    return int(psql("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
                    " AND query LIKE '%FROM ticket_types WHERE id = ANY%FOR NO KEY UPDATE%'").strip())


def test_checkout_rechecks_max_per_order_under_lock(client):
    _, tok, org = owner_with_org(client)
    ev, (tt,) = sale_event(client, tok, org["id"],
                           [{"price_cents": 100, "quantity": 4, "max_per_order": 2}])
    _, buyer = register_user(client)

    editor = subprocess.Popen(
        ["docker", "compose", "exec", "-T", "db", "psql", "-U", "gatehouse", "-d", "gatehouse",
         "-At", "-v", "ON_ERROR_STOP=1"],
        cwd=REPO_ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    result = {}
    try:
        editor.stdin.write("BEGIN;\nUPDATE ticket_types SET price_cents = 200, max_per_order = 1"
                           f" WHERE id = {sql_literal(tt['id'])};\nSELECT 'edit-held';\n")
        editor.stdin.flush()
        seen = []
        while not seen or seen[-1] != "edit-held":
            line = editor.stdout.readline()
            assert line, f"psql exited early: {seen} {editor.stderr.read()[:500]}"
            seen.append(line.strip())
        assert "UPDATE 1" in seen, seen

        def checkout():
            with new_client() as c:
                result["r"] = post_order(c, buyer, ev["id"], lines((tt, 2)))

        worker = threading.Thread(target=checkout)
        worker.start()
        deadline = time.monotonic() + 15
        while _waiting_on_ticket_type_lock() == 0:
            assert worker.is_alive(), f"checkout finished without waiting: {result['r'].text}"
            assert time.monotonic() < deadline, "checkout never waited on the ticket type lock"
            time.sleep(0.1)
        editor.stdin.write("COMMIT;\n")
        editor.stdin.close()
        assert editor.wait(timeout=30) == 0, editor.stderr.read()[:500]
        worker.join(timeout=30)
    finally:
        if editor.poll() is None:
            editor.kill()

    assert_error(result["r"], 400, "max_per_order_exceeded")
    assert public_remaining(client, ev["id"])[tt["id"]] == 4
    assert reconcile_rows() == []
