"""H9/H10: deterministic DNS tests of the specified SSRF boundary.

Run inside the app container to use its dependencies and generated settings.
DNS is mocked; these tests never rely on external DNS services.
"""
import textwrap

from conftest import docker_compose


PRELUDE = '''
import socket
from unittest.mock import patch
from app.webhooks.ssrf import resolve
from app.settings import settings
from app.core.errors import ApiError
object.__setattr__(settings, 'webhook_allowed_hosts', frozenset())
def addresses(*ips):
    return [(socket.AF_INET6 if ':' in ip else socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 80)) for ip in ips]
def rejected(url, *, delivery=False):
    try:
        resolve(url, delivery=delivery)
    except ApiError as exc:
        assert exc.status == 400 and exc.code == 'validation_error'
    else:
        raise AssertionError('unsafe URL was accepted')
'''


def check(script):
    docker_compose('exec', '-T', 'app', 'python', '-c', PRELUDE + textwrap.dedent(script))


def test_ssrf_every_dns_answer_checked():
    check('''
        for ips in [('8.8.8.8', '127.0.0.1'), ('127.0.0.1', '8.8.8.8'),
                    ('8.8.8.8', '169.254.169.254'), ('8.8.8.8', '::1'),
                    ('8.8.8.8', '100.64.0.1')]:
            with patch('socket.getaddrinfo', return_value=addresses(*ips)):
                rejected('http://mixed.test/hook')
                rejected('http://mixed.test/hook', delivery=True)
        with patch('socket.getaddrinfo', return_value=addresses('8.8.8.8', '1.1.1.1')):
            parsed, ip = resolve('https://global.test/hook', delivery=True)
            assert parsed.hostname == 'global.test'
            assert ip in {'8.8.8.8', '1.1.1.1'}
    ''')


def test_ssrf_mapped_ipv6_unwrapped_before_is_global():
    check('''
        for ip in ['::ffff:127.0.0.1', '::ffff:10.0.0.1', '::ffff:169.254.169.254',
                   '::ffff:100.64.0.1', '::ffff:192.0.0.1']:
            with patch('socket.getaddrinfo', return_value=addresses(ip)):
                rejected('http://mapped.test/hook')
                rejected('http://mapped.test/hook', delivery=True)
        with patch('socket.getaddrinfo', return_value=addresses('::ffff:8.8.8.8')):
            parsed, ip = resolve('http://mapped.test/hook', delivery=True)
            assert ip is not None
    ''')


def test_ssrf_dns_rebinding_rechecks_on_delivery():
    check('''
        with patch('socket.getaddrinfo', return_value=addresses('8.8.8.8')):
            resolve('https://rebind.test/hook')
        with patch('socket.getaddrinfo', return_value=addresses('127.0.0.1')):
            rejected('https://rebind.test/hook', delivery=True)
    ''')


def test_ssrf_allowlist_exact_and_case_insensitive():
    check('''
        object.__setattr__(settings, 'webhook_allowed_hosts', frozenset({'allowed.test'}))
        with patch('socket.getaddrinfo', return_value=addresses('127.0.0.1')):
            parsed, ip = resolve('http://ALLOWED.TEST/hook', delivery=True)
            assert ip == '127.0.0.1'
            rejected('http://allowed.test.evil/hook', delivery=True)
            rejected('http://evilallowed.test/hook', delivery=True)
            rejected('http://evil.test/#allowed.test', delivery=True)
            rejected('http://allowed.test@evil.test/hook', delivery=True)
            rejected('http://user:secret@allowed.test/hook', delivery=True)
    ''')


def test_delivery_connects_to_validated_ip_with_host_and_sni():
    check('''
        import anyio
        import httpx
        from app.webhooks.delivery import send
        original_client = httpx.AsyncClient
        seen = []
        async def receive(request):
            seen.append(request)
            return httpx.Response(204)
        def client(*args, **kwargs):
            assert kwargs.get('follow_redirects', False) is False
            kwargs['transport'] = httpx.MockTransport(receive)
            return original_client(*args, **kwargs)
        async def run():
            with patch('socket.getaddrinfo', return_value=addresses('8.8.8.8')):
                with patch('httpx.AsyncClient', side_effect=client):
                    await send('https://hooks.test:8443/path?q=value', b'{"id":"stable"}', '123', 'signature')
        anyio.run(run)
        assert len(seen) == 1
        request = seen[0]
        assert request.url.host == '8.8.8.8'
        assert request.url.port == 8443
        assert request.headers['host'] == 'hooks.test:8443'
        assert request.extensions['sni_hostname'] in ('hooks.test', b'hooks.test')
        assert request.content == b'{"id":"stable"}'
        assert request.headers['x-gatehouse-timestamp'] == '123'
        assert request.headers['x-gatehouse-signature'] == 'sha256=signature'
    ''')


def test_delivery_five_second_absolute_deadline():
    check('''
        import anyio
        import httpx
        import time
        from app.webhooks.delivery import send
        original_client = httpx.AsyncClient
        async def receive(request):
            await anyio.sleep(7)
            return httpx.Response(204)
        def client(*args, **kwargs):
            kwargs['transport'] = httpx.MockTransport(receive)
            return original_client(*args, **kwargs)
        async def run():
            with patch('socket.getaddrinfo', return_value=addresses('8.8.8.8')):
                with patch('httpx.AsyncClient', side_effect=client):
                    start = time.monotonic()
                    try:
                        status = await send('https://hooks.test/slow', b'{}', '123', 'signature')
                        assert status is None
                    except (TimeoutError, httpx.TimeoutException):
                        pass
                    assert 4.5 <= time.monotonic() - start < 6
        anyio.run(run)
    ''')
