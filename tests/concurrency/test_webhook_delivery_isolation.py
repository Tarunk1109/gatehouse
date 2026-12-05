"""Fable finding 1 (DECISIONS 145): one hanging webhook endpoint must not delay other
orgs' deliveries, order expiry or waitlist promotion, and a webhook never has more than
one delivery in flight.

Needs the stack started with WEBHOOK_ALLOWED_HOSTS=host.docker.internal (the receiver).
"""
import time

from conftest import (
    auth, backdate_order, create_order, get_order, lines, owner_with_org, register_user,
    sale_event,
)
from contract.test_p4_webhooks import add_hook, hooks, receiver, wait_until  # noqa: F401

BACKLOG = 8


def test_hanging_endpoint_does_not_block_other_work(client, receiver):
    base, records = receiver
    _, slow_tok, slow_org = owner_with_org(client)
    slow_hook = add_hook(client, slow_tok, slow_org['id'], base + '/slow', ['order.paid'])
    try:
        event, (tt,) = sale_event(client, slow_tok, slow_org['id'], [{'price_cents': 0, 'quantity': 50}])
        for _ in range(BACKLOG):
            create_order(client, slow_tok, event['id'], lines((tt, 1)))
        wait_until(lambda: any(r['path'] == '/slow' for r in records), timeout=10)
        first_slow = min(r['time'] for r in records if r['path'] == '/slow')

        # Another org's delivery arrives promptly while the slow backlog is pending.
        _, fast_tok, fast_org = owner_with_org(client)
        add_hook(client, fast_tok, fast_org['id'], base + '/fast', ['order.paid'])
        fast_event, (fast_tt,) = sale_event(client, fast_tok, fast_org['id'],
                                            [{'price_cents': 0, 'quantity': 5}])
        start = time.monotonic()
        create_order(client, fast_tok, fast_event['id'], lines((fast_tt, 1)))
        wait_until(lambda: any(r['path'] == '/fast' for r in records), timeout=20)
        fast_at = min(r['time'] for r in records if r['path'] == '/fast')
        assert fast_at - start < 3, f'other org waited {fast_at - start:.1f}s behind a hanging endpoint'

        # Order expiry still runs on time.
        priced, (priced_tt,) = sale_event(client, fast_tok, fast_org['id'],
                                          [{'price_cents': 500, 'quantity': 5}])
        _, b_tok = register_user(client)
        order = create_order(client, b_tok, priced['id'], lines((priced_tt, 1)))['order']
        backdate_order(order['id'])
        expired_at = time.monotonic()
        wait_until(lambda: get_order(client, b_tok, order['id']).json()['order']['status'] == 'expired',
                   timeout=20)
        assert time.monotonic() - expired_at < 3, 'order expiry delayed by webhook delivery'

        # At most one request to the hanging webhook at a time (each takes the full 5 s).
        time.sleep(max(0.0, first_slow + 4.5 - time.monotonic()))
        window = [r for r in records if r['path'] == '/slow' and r['time'] < first_slow + 4.5]
        assert len(window) == 1, f'{len(window)} concurrent deliveries to one webhook'
    finally:
        client.delete(hooks(slow_org['id']) + '/' + slow_hook['webhook']['id'], headers=auth(slow_tok))
