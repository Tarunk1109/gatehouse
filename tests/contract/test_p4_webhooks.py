"""P4 H1-H11 and TA21/22, derived from SPEC and Addendum A.

Receiver integration: start app with WEBHOOK_ALLOWED_HOSTS=host.docker.internal.
The receiver uses a host port reachable through compose's host-gateway mapping.
"""
import hashlib
import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import (auth, assert_error, assert_page, assert_ts, owner_with_org,
                      sale_event, create_order, post_order, lines, idem_key,
                      new_member, create_team, staff_in_teams, remove_team_member,
                      create_event, create_ticket_type, pay_order, register_user,
                      docker_compose, wait_for_health, run_parallel, new_client,
                      post_refund, refund_tickets, ledger_all)

TYPES = ['order.paid', 'order.refunded', 'ticket.checked_in', 'waitlist.promoted', 'event.cancelled']


@pytest.fixture
def receiver():
    records = []
    lock = threading.Lock()
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            with lock:
                records.append({'path': self.path, 'body': body,
                                'headers': {k.lower(): v for k, v in self.headers.items()}, 'time': time.monotonic()})
            if self.path.startswith('/slow'):
                time.sleep(7)
            self.send_response(302 if self.path.startswith('/redirect') else 503 if self.path.startswith('/fail') else 204)
            if self.path.startswith('/redirect'):
                self.send_header('Location', '/redirect-target')
            self.end_headers()
        def do_GET(self):
            with lock:
                records.append({'path': self.path, 'body': b'', 'headers': {k.lower(): v for k, v in self.headers.items()}, 'time': time.monotonic()})
            self.send_response(204)
            self.end_headers()
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('0.0.0.0', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://host.docker.internal:{server.server_port}'
    yield base, records
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def hooks(org):
    return f'/api/orgs/{org}/webhooks'


def add_hook(client, token, org, url, types=None):
    r = client.post(hooks(org), headers=auth(token), json={'url': url, 'events': types or TYPES})
    assert r.status_code == 201, r.text
    body = r.json()
    assert set(body) == {'webhook', 'secret'}
    assert isinstance(body['secret'], str) and len(body['secret']) >= 32
    assert 'secret' not in body['webhook']
    return body


def wait_until(fn, timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(.1)
    raise AssertionError('timed out waiting for webhook delivery')


def attempts(client, token, org, hook):
    return assert_page(client.get(hooks(org) + '/' + hook + '/deliveries', headers=auth(token)))['items']


def paid_action(client, token, org):
    event, (tt,) = sale_event(client, token, org, [{'price_cents': 0, 'quantity': 20}])
    return event, tt, create_order(client, token, event['id'], lines((tt, 1)))


def test_webhook_crud(client, receiver):
    base, _ = receiver
    _, token, org = owner_with_org(client)
    oid = org['id']
    _, staff = new_member(client, token, oid)
    created = add_hook(client, token, oid, base + '/ok')
    hook = created['webhook']
    assert hook['url'] == base + '/ok'
    assert set(hook['events']) == set(TYPES)
    page = assert_page(client.get(hooks(oid), headers=auth(token)))
    assert [x['id'] for x in page['items']] == [hook['id']]
    assert created['secret'] not in json.dumps(page)
    assert 'secret' not in page['items'][0]
    assert attempts(client, token, oid, hook['id']) == []
    for method, path in [('POST', hooks(oid)), ('GET', hooks(oid)),
                         ('DELETE', hooks(oid) + '/' + hook['id']),
                         ('GET', hooks(oid) + '/' + hook['id'] + '/deliveries')]:
        assert_error(client.request(method, path, headers=auth(staff), content=b'{'), 403, 'forbidden')
        assert_error(client.request(method, path, content=b'{'), 401, 'unauthenticated')
    assert_error(client.get(hooks(oid) + '?limit=0', headers=auth(token)), 400, 'validation_error')
    assert_error(client.get(hooks(oid) + '?cursor=bogus', headers=auth(token)), 400, 'validation_error')
    assert client.delete(hooks(oid) + '/' + hook['id'], headers=auth(token)).status_code == 204
    assert_error(client.get(hooks(oid) + '/' + hook['id'] + '/deliveries', headers=auth(token)), 404, 'not_found')


@pytest.mark.parametrize('url', ['ftp://example.com', 'file:///etc/passwd', 'gopher://example.com',
                                 'http://user:pass@example.com', 'http://user@example.com',
                                 'http://127.0.0.1', 'http://0.0.0.0', 'http://[::1]',
                                 'http://[::ffff:127.0.0.1]', 'http://169.254.169.254',
                                 'http://10.0.0.1', 'http://192.168.1.1', 'http://localhost.',
                                 'http://2130706433', 'http://0x7f000001', 'http://0177.0.0.1',
                                 'http://db'])
def test_url_scheme_ssrf_matrix(client, url):
    _, token, org = owner_with_org(client)
    assert_error(client.post(hooks(org['id']), headers=auth(token), json={'url': url, 'events': ['order.paid']}),
                 400, 'validation_error')


def test_allowed_hosts_exact_case_insensitive(client, receiver):
    base, _ = receiver
    _, token, org = owner_with_org(client)
    add_hook(client, token, org['id'], base.replace('host.docker.internal', 'HOST.DOCKER.INTERNAL'))
    # Userinfo and fragments never turn the actual target into the allowlisted host.
    for url in ['http://host.docker.internal@127.0.0.1', 'http://127.0.0.1/#host.docker.internal']:
        assert_error(client.post(hooks(org['id']), headers=auth(token), json={'url': url, 'events': ['order.paid']}),
                     400, 'validation_error')


def test_payload_signature_and_deliveries_list(client, receiver):
    base, records = receiver
    _, token, org = owner_with_org(client)
    created = add_hook(client, token, org['id'], base + '/ok', ['order.paid'])
    event, tt, body = paid_action(client, token, org['id'])
    wait_until(lambda: records)
    assert len(records) == 1
    record = records[0]
    payload = json.loads(record['body'])
    assert set(payload) == {'id', 'type', 'created_at', 'data'}
    assert payload['id'] and payload['type'] == 'order.paid'
    assert_ts(payload['created_at'])
    assert payload['data'] == {'order': body['order']}
    assert body['tickets'][0]['code'] not in record['body'].decode()
    timestamp = record['headers']['x-gatehouse-timestamp']
    assert timestamp.isdigit() and abs(time.time() - int(timestamp)) < 30
    digest = hmac.new(created['secret'].encode(), timestamp.encode() + b'.' + record['body'], hashlib.sha256).hexdigest()
    assert record['headers']['x-gatehouse-signature'] == 'sha256=' + digest
    rows = wait_until(lambda: attempts(client, token, org['id'], created['webhook']['id']))
    assert len(rows) == 1 and rows[0]['status_code'] == 204
    assert_ts(rows[0]['created_at'])
    assert created['secret'] not in json.dumps(rows)


def test_async_delivery_timeout(client, receiver):
    base, records = receiver
    _, token, org = owner_with_org(client)
    created = add_hook(client, token, org['id'], base + '/slow', ['order.paid'])
    event, (tt,) = sale_event(client, token, org['id'], [{'price_cents': 0}])
    start = time.monotonic()
    create_order(client, token, event['id'], lines((tt, 1)))
    assert time.monotonic() - start < 3
    rows = wait_until(lambda: attempts(client, token, org['id'], created['webhook']['id']), timeout=12)
    assert rows[0]['status_code'] is None


@pytest.mark.parametrize('route,status', [('/fail', 503), ('/redirect', 302)])
def test_retry_schedule_no_redirects(client, receiver, route, status):
    base, records = receiver
    _, token, org = owner_with_org(client)
    created = add_hook(client, token, org['id'], base + route, ['order.paid'])
    paid_action(client, token, org['id'])
    base_seconds = int(os.environ.get('WEBHOOK_RETRY_BASE_SECONDS', '2'))
    wait_until(lambda: len(attempts(client, token, org['id'], created['webhook']['id'])) == 5,
               timeout=base_seconds * 16 + 20)
    assert len(records) == 5
    assert all(r['path'] == route for r in records)
    payloads = [json.loads(r['body']) for r in records]
    assert all(p == payloads[0] for p in payloads)
    for n, (first, second) in enumerate(zip(records, records[1:])):
        assert second['time'] - first['time'] >= base_seconds * 2 ** n - .25
    rows = attempts(client, token, org['id'], created['webhook']['id'])
    assert [x['status_code'] for x in rows] == [status] * 5
    time.sleep(base_seconds + 1)
    assert len(records) == 5


def test_exactly_once_logical_concurrent_action(client, receiver):
    base, records = receiver
    _, token, org = owner_with_org(client)
    add_hook(client, token, org['id'], base + '/ok', ['order.paid'])
    event, (tt,) = sale_event(client, token, org['id'], [{'price_cents': 0}])
    key = idem_key()
    def action():
        with new_client() as c:
            return post_order(c, token, event['id'], lines((tt, 1)), key=key)
    results = run_parallel(action, [()] * 8)
    assert all(r.status_code == 201 for r in results)
    assert len({r.json()['order']['id'] for r in results}) == 1
    wait_until(lambda: records)
    time.sleep(1)
    assert len(records) == 1


@pytest.mark.docker
def test_exactly_once_restart(client, receiver):
    base, records = receiver
    _, token, org = owner_with_org(client)
    created = add_hook(client, token, org['id'], base + '/fail', ['order.paid'])
    paid_action(client, token, org['id'])
    wait_until(lambda: attempts(client, token, org['id'], created['webhook']['id']))
    docker_compose('restart', 'app')
    assert wait_for_health()
    wait_until(lambda: len(attempts(client, token, org['id'], created['webhook']['id'])) == 5, timeout=60)
    assert len({json.loads(r['body'])['id'] for r in records}) == 1
    assert len(records) >= 5  # HTTP replay after a crash is permitted; logical id stays stable.


def test_lead_webhooks_crud_and_filtering(client, receiver):
    base, records = receiver
    _, owner, org = owner_with_org(client)
    oid = org['id']
    left, right = create_team(client, owner, oid), create_team(client, owner, oid)
    lead_user, lead = staff_in_teams(client, owner, oid, (left, 'lead'))
    _, other = staff_in_teams(client, owner, oid, (right, 'lead'))
    own_hook = add_hook(client, owner, oid, base + '/owner', ['order.paid'])
    lead_hook = add_hook(client, lead, oid, base + '/lead', ['order.paid'])
    other_hook = add_hook(client, other, oid, base + '/other', ['order.paid'])
    assert [x['id'] for x in assert_page(client.get(hooks(oid), headers=auth(lead)))['items']] == [lead_hook['webhook']['id']]
    assert len(assert_page(client.get(hooks(oid), headers=auth(owner)))['items']) == 3
    for inaccessible in (own_hook, other_hook):
        p = hooks(oid) + '/' + inaccessible['webhook']['id']
        assert_error(client.delete(p, headers=auth(lead)), 404, 'not_found')
        assert_error(client.get(p + '/deliveries', headers=auth(lead)), 404, 'not_found')
    for team in (left, right, None):
        event, (tt,) = sale_event(client, owner, oid, [{'price_cents': 0}], team_id=team['id'] if team else None)
        create_order(client, owner, event['id'], lines((tt, 1)))
    wait_until(lambda: len(records) >= 5)
    assert [r['path'] for r in records].count('/owner') == 3
    assert [r['path'] for r in records].count('/lead') == 1
    assert [r['path'] for r in records].count('/other') == 1
    assert remove_team_member(client, owner, oid, left['id'], lead_user['id']).status_code == 204
    event, (tt,) = sale_event(client, owner, oid, [{'price_cents': 0}], team_id=left['id'])
    create_order(client, owner, event['id'], lines((tt, 1)))
    wait_until(lambda: len(records) >= 6)
    time.sleep(1)
    assert len(records) == 6 and [r['path'] for r in records].count('/lead') == 1
    assert client.delete(hooks(oid) + '/' + lead_hook['webhook']['id'], headers=auth(owner)).status_code == 204


def test_event_types_fire(client, receiver):
    base, records = receiver
    _, owner, org = owner_with_org(client)
    oid = org['id']
    add_hook(client, owner, oid, base + '/ok')
    event, (tt,) = sale_event(client, owner, oid, [{'price_cents': 100, 'quantity': 2}])
    order = create_order(client, owner, event['id'], lines((tt, 2)))['order']
    paid = pay_order(client, owner, order['id'])
    assert paid.status_code == 200, paid.text
    tickets = paid.json()['tickets']
    r = client.post(f'/api/orgs/{oid}/events/{event["id"]}/check-in',
                    headers=auth(owner), json={'code': tickets[0]['code']})
    assert r.status_code == 200, r.text
    _, waiter = register_user(client)
    waitpath = f'/api/events/{event["id"]}/ticket-types/{tt["id"]}/waitlist'
    r = client.post(waitpath, headers=auth(waiter))
    assert r.status_code == 201, r.text
    r = client.post(f'/api/orgs/{oid}/orders/{order["id"]}/refunds',
                    headers={**auth(owner), 'Idempotency-Key': idem_key()},
                    json={'ticket_ids': [tickets[1]['id']]})
    assert r.status_code == 201, r.text
    r = client.post(f'/api/orgs/{oid}/events/{event["id"]}/cancel', headers=auth(owner))
    assert r.status_code == 200, r.text
    wait_until(lambda: set(TYPES) <= {json.loads(r['body'])['type'] for r in records})
    assert all(t['code'].encode() not in record['body'] for t in tickets for record in records)
    payloads = [json.loads(r['body']) for r in records]
    assert len({p['id'] for p in payloads}) == len(payloads)
    for p in payloads:
        assert set(p) == {'id', 'type', 'created_at', 'data'}
        assert_ts(p['created_at'])
        expected = {'order.paid': {'order'}, 'order.refunded': {'order', 'refund'},
                    'ticket.checked_in': {'ticket'}, 'waitlist.promoted': {'order'},
                    'event.cancelled': {'event'}}[p['type']]
        assert set(p['data']) == expected


@pytest.mark.parametrize('body', [None, [], {'url': None, 'events': ['order.paid']},
                                  {'url': 3, 'events': ['order.paid']},
                                  {'url': 'https://example.com', 'events': []},
                                  {'url': 'https://example.com', 'events': ['unknown.type']},
                                  {'url': 'https://example.com', 'events': 'order.paid'},
                                  {'url': 'https://example.com', 'events': ['order.paid'], 'secret': 'chosen'},
                                  {'url': 'https://example.com/\u0000', 'events': ['order.paid']}])
def test_webhook_input_validation(client, body):
    _, token, org = owner_with_org(client)
    r = client.post(hooks(org['id']), headers={**auth(token), 'Content-Type': 'application/json'}, content=json.dumps(body))
    assert_error(r, 400, 'validation_error')


def test_refund_webhook_once_per_refund(client, receiver):
    """F7: each committed refund has one matching webhook and ledger entry."""
    base, records = receiver
    _, owner, org = owner_with_org(client)
    oid = org['id']
    hook = add_hook(client, owner, oid, base + '/ok', ['order.refunded'])['webhook']
    event, (tt,) = sale_event(client, owner, oid, [{'price_cents': 350, 'quantity': 3}])
    pending = create_order(client, owner, event['id'], lines((tt, 3)))
    order_id = pending['order']['id']
    paid = pay_order(client, owner, order_id)
    assert paid.status_code == 200, paid.text
    tickets = paid.json()['tickets']

    key = idem_key()
    first = refund_tickets(client, owner, oid, order_id, [tickets[0]], key=key)
    replay = refund_tickets(client, owner, oid, order_id, [tickets[0]], key=key)
    assert replay == first
    # A mixed valid/void request must neither refund its valid ticket nor emit.
    assert_error(post_refund(client, owner, oid, order_id, tickets[:2]), 409, 'already_refunded')
    second = refund_tickets(client, owner, oid, order_id, tickets[1:])
    assert first['order']['status'] == 'partially_refunded'
    assert second['order']['status'] == 'refunded'

    wait_until(lambda: len(attempts(client, owner, oid, hook['id'])) == 2)
    time.sleep(1)  # Give an erroneous replay/failure delivery time to arrive too.
    assert len(records) == 2
    payloads = [json.loads(record['body']) for record in records]
    assert len({payload['id'] for payload in payloads}) == 2
    assert all(payload['type'] == 'order.refunded' for payload in payloads)
    by_refund = {payload['data']['refund']['id']: payload for payload in payloads}
    for response in (first, second):
        payload = by_refund[response['refund']['id']]
        assert payload['data'] == response
        assert_ts(payload['created_at'])
    assert all(ticket['code'].encode() not in record['body']
               for ticket in tickets for record in records)
    assert [row['status_code'] for row in attempts(client, owner, oid, hook['id'])] == [204, 204]

    entries, _ = ledger_all(client, owner, oid)
    refunds = [entry for entry in entries if entry['order_id'] == order_id and entry['type'] == 'refund']
    assert len(refunds) == 2
    assert {entry['refund_id']: entry['amount_cents'] for entry in refunds} == {
        first['refund']['id']: 350, second['refund']['id']: 700,
    }
