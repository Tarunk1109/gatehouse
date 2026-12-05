"""Regressions for the Fable review findings (harness/review-findings.md, "Final read-only
review after e0409bf"). Each test reproduces one finding; the app was fixed, not the test.

The registration tests that need a host which passes the address check use the suite's
allowlisted receiver host (start the stack with WEBHOOK_ALLOWED_HOSTS=host.docker.internal),
so only URL parsing decides the result. In-container tests mock DNS, as in
tests/security/test_p4_ssrf_dns.py.
"""
import pytest

from conftest import (
    assert_error, assert_ticket_shape, auth, create_order, fetch_ticket, idem_key, lines,
    owner_with_org, post_order, register_user, sale_event, unique_email,
)
from security.test_p4_ssrf_dns import check
from seat_helpers import seat_line, venue

RECEIVER = 'http://host.docker.internal:9'


def hooks(org_id):
    return f'/api/orgs/{org_id}/webhooks'


def register(client, token, org_id, url):
    return client.post(hooks(org_id), headers=auth(token), json={'url': url, 'events': ['order.paid']})


# --- Finding 3: unresolvable hosts and metadata names are 400 at registration (DECISIONS 141)

@pytest.mark.parametrize('url', [
    'https://does-not-exist.invalid/hook',
    'http://metadata.google.internal/computeMetadata/v1/',
    'http://METADATA.GOOGLE.INTERNAL./computeMetadata/v1/',
    'http://metadata/computeMetadata/v1/',
])
def test_registration_rejects_unresolvable_and_metadata_hosts(client, url):
    _, token, org = owner_with_org(client)
    assert_error(register(client, token, org['id'], url), 400, 'validation_error')


def test_metadata_names_blocked_even_when_they_resolve_publicly():
    check('''
        with patch('socket.getaddrinfo', return_value=addresses('8.8.8.8')):
            for host in ('metadata.google.internal', 'METADATA.google.internal.', 'metadata'):
                rejected(f'http://{host}/computeMetadata/v1/')
                rejected(f'http://{host}/computeMetadata/v1/', delivery=True)
        with patch('socket.getaddrinfo', side_effect=socket.gaierror()):
            rejected('https://nowhere.test/hook')
            rejected('https://nowhere.test/hook', delivery=True)
        # An allowlisted host is exempt from both rules at registration.
        object.__setattr__(settings, 'webhook_allowed_hosts', frozenset({'metadata', 'later.test'}))
        with patch('socket.getaddrinfo', side_effect=socket.gaierror()):
            assert resolve('http://later.test/hook')[1] is None
            rejected('http://later.test/hook', delivery=True)
        with patch('socket.getaddrinfo', return_value=addresses('10.0.0.5')):
            assert resolve('http://metadata/hook')[1] == '10.0.0.5'
    ''')


# --- Finding 2: DNS at registration has a 2 s deadline and holds no DB connection (DECISIONS 142)

def test_registration_dns_lookup_times_out():
    check('''
        import time
        def silent(*args, **kwargs):
            time.sleep(4)
            return addresses('8.8.8.8')
        with patch('socket.getaddrinfo', side_effect=silent):
            start = time.monotonic()
            rejected('https://silent-dns.test/hook')
            assert time.monotonic() - start < 3
    ''')


def test_registration_resolves_without_a_db_connection(client):
    _, token, org = owner_with_org(client)
    check(f'''
        import anyio
        import httpx
        from app.core.db import engine
        from app.main import app
        from app.webhooks import routes
        held = []
        real = routes.resolve
        def spy(url, **kwargs):
            held.append(engine.pool.checkedout())
            with patch('socket.getaddrinfo', return_value=addresses('8.8.8.8')):
                return real(url, **kwargs)
        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url='http://app') as c:
                return await c.post('/api/orgs/{org["id"]}/webhooks',
                                    headers={{'Authorization': 'Bearer {token}'}},
                                    json={{'url': 'https://public.test/hook', 'events': ['order.paid']}})
        with patch.object(routes, 'resolve', side_effect=spy):
            response = anyio.run(run)
        assert response.status_code == 201, response.status_code
        assert held == [0], held
    ''')


# --- Finding 4: one parser at registration and delivery; whitespace/control chars are 400
# (DECISIONS 143)

@pytest.mark.parametrize('url', [
    RECEIVER + '/a\tb', RECEIVER + '/a\nb', RECEIVER + '/a\rb', ' ' + RECEIVER + '/x',
    RECEIVER + '/x ', RECEIVER + '/a b', RECEIVER + '/a\x7fb', RECEIVER + '/a\x1fb',
    RECEIVER + '/a\u200bb', RECEIVER + '/a\u00a0b',
    'http://host.docker.internal:0/x', 'http://host.docker.internal:70000/x',
    'http://host.docker.internal\t/x',
])
def test_registration_rejects_urls_delivery_cannot_send(client, url):
    _, token, org = owner_with_org(client)
    assert_error(register(client, token, org['id'], url), 400, 'validation_error')


def test_registration_accepts_clean_allowlisted_url(client):
    _, token, org = owner_with_org(client)
    r = register(client, token, org['id'], RECEIVER + '/clean?x=1')
    assert r.status_code == 201, r.text


def test_delivery_sends_idna_host_and_same_parse():
    check('''
        import anyio
        import httpx
        from app.webhooks.delivery import send
        from app.webhooks.ssrf import parse
        original_client = httpx.AsyncClient
        seen = []
        async def receive(request):
            seen.append(request)
            return httpx.Response(204)
        def client(*args, **kwargs):
            kwargs['transport'] = httpx.MockTransport(receive)
            return original_client(*args, **kwargs)
        async def run():
            with patch('socket.getaddrinfo', return_value=addresses('8.8.8.8')):
                with patch('httpx.AsyncClient', side_effect=client):
                    await send('https://b\u00fccher.test/p', b'{}', '1', 'sig')
        anyio.run(run)
        assert seen[0].headers['host'] == 'xn--bcher-kva.test'
        assert seen[0].extensions['sni_hostname'] in ('xn--bcher-kva.test', b'xn--bcher-kva.test')
        assert parse('https://b\u00fccher.test/p').hostname == 'xn--bcher-kva.test'
        for bad in ('http://a.test/\\tx', 'http://a.test:0/', 'http://u@a.test/'):
            rejected(bad)
            rejected(bad, delivery=True)
    ''')


# --- Finding 5: a transfer never reveals whether the recipient has an account (DECISIONS 108)

def test_transfer_holder_name_null_for_account_and_non_account(client):
    _, token, org = owner_with_org(client)
    event, (tt,) = sale_event(client, token, org['id'], [{'price_cents': 0, 'quantity': 10}])
    buyer, b_tok = register_user(client, name='Buyer Person')
    recipient, r_tok = register_user(client, name='Secret Recipient Name')
    stranger = unique_email('noaccount')
    t1, t2 = create_order(client, b_tok, event['id'], lines((tt, 2)))['tickets']

    r1 = client.post(f"/api/tickets/{t1['id']}/transfer", headers=auth(b_tok),
                     json={'to_email': recipient['email']})
    r2 = client.post(f"/api/tickets/{t2['id']}/transfer", headers=auth(b_tok),
                     json={'to_email': stranger})
    assert r1.status_code == r2.status_code == 200
    assert 'Secret Recipient Name' not in r1.text
    m1, m2 = r1.json()['ticket'], r2.json()['ticket']
    assert m1['holder_name'] is None and m2['holder_name'] is None
    assert set(m1) == set(m2)
    assert_ticket_shape(m1, holder={'email': recipient['email'], 'name': None}, code_hidden=True)
    assert fetch_ticket(client, r_tok, t1['id'])['holder_name'] is None


# --- Finding 6: over max_per_order is max_per_order_exceeded at any size (DECISIONS 146)

@pytest.mark.parametrize('quantity', [11, 1_001, 1_000_001, 2**31, 2**63, 10**30, 10**4000],
                         ids=lambda q: f'{len(str(q))}-digits')
def test_quantity_over_max_per_order_any_size(client, quantity):
    _, token, org = owner_with_org(client)
    event, (tt,) = sale_event(client, token, org['id'], [{'price_cents': 0, 'quantity': 100}])
    _, b_tok = register_user(client)
    assert_error(post_order(client, b_tok, event['id'], lines((tt, quantity))),
                 400, 'max_per_order_exceeded')
    assert_error(post_order(client, b_tok, event['id'], lines((tt, quantity), (tt, quantity))),
                 400, 'max_per_order_exceeded')


@pytest.mark.parametrize('literal', ['9' * 4301, '9' * 20000], ids=len)
def test_quantity_longer_than_json_int_limit(client, literal):
    _, token, org = owner_with_org(client)
    event, (tt,) = sale_event(client, token, org['id'], [{'price_cents': 0, 'quantity': 100}])
    _, b_tok = register_user(client)
    body = '{"items":[{"ticket_type_id":"%s","quantity":%s}]}' % (tt['id'], literal)
    r = client.post(f"/api/events/{event['id']}/orders", content=body.encode(),
                    headers={**auth(b_tok), 'Idempotency-Key': idem_key(),
                             'Content-Type': 'application/json'})
    assert_error(r, 400, 'max_per_order_exceeded')
    negative = body.replace(literal, '-' + literal)
    r = client.post(f"/api/events/{event['id']}/orders", content=negative.encode(),
                    headers={**auth(b_tok), 'Idempotency-Key': idem_key(),
                             'Content-Type': 'application/json'})
    assert_error(r, 400, 'validation_error')


@pytest.mark.parametrize('quantity', ['5', 5.0, 1e30, True, None, [5], {'n': 5}, 0, -1])
def test_quantity_wrong_type_or_below_one_is_validation_error(client, quantity):
    _, token, org = owner_with_org(client)
    event, (tt,) = sale_event(client, token, org['id'], [{'price_cents': 0, 'quantity': 100}])
    _, b_tok = register_user(client)
    items = [{'ticket_type_id': tt['id'], 'quantity': quantity}]
    assert_error(post_order(client, b_tok, event['id'], items), 400, 'validation_error')


@pytest.mark.parametrize('count', [11, 1_001, 1_100])
def test_seat_count_over_max_per_order_any_size(client, count):
    labels = [f'S{i}' for i in range(1_100)]
    token, oid, eid, tt = venue(client, labels, price_cents=0)
    _, b_tok = register_user(client)
    assert_error(post_order(client, b_tok, eid, [seat_line(tt, *labels[:count])]),
                 400, 'max_per_order_exceeded')
    # An unknown label is still validation_error first (DECISIONS 119).
    assert_error(post_order(client, b_tok, eid, [seat_line(tt, *labels[:count], 'NOPE')]),
                 400, 'validation_error')
