"""Outgoing webhook URLs must not expose token credentials in app logs (SPEC secrets)."""
from conftest import (
    create_order, docker_compose, register_user, transfer_ticket, unique_suffix,
)
from contract.test_p4_webhooks import add_hook, attempts, receiver, wait_until
from seat_helpers import seat_line, venue


def test_webhook_query_token_absent_from_logs(client, receiver):
    base, records = receiver
    owner, oid, eid, tt = venue(client, ['A1'], price_cents=0)
    _, buyer = register_user(client)
    recipient, _ = register_user(client)
    marker = 'webhook-log-credential-' + unique_suffix(32)
    hook = add_hook(client, owner, oid, base + '/callback?token=' + marker,
                    ['ticket.transferred'])
    ticket = create_order(client, buyer, eid, [seat_line(tt, 'A1')])['tickets'][0]
    transfer_ticket(client, buyer, ticket['id'], recipient['email'])
    wait_until(lambda: len(attempts(client, owner, oid, hook['webhook']['id'])) == 1)
    rows = attempts(client, owner, oid, hook['webhook']['id'])
    assert rows[0]['status_code'] == 204
    # Confirm the credential was used in a real delivery before checking privacy.
    assert len(records) == 1
    credential_was_sent = records[0]['path'].endswith('/callback?token=' + marker)
    assert credential_was_sent, 'Webhook did not use its registered credential URL'
    logs = docker_compose('logs', 'app')
    leaked = marker in logs
    assert not leaked, 'Webhook URL credential leaked into application logs'
