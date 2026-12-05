"""Parse once, resolve once, validate every address, and return a pinned destination.

Registration and delivery both go through `resolve`, so a URL is judged by the
same parser (httpx's, which delivery sends with) at both points.
"""
import ipaddress
import socket
import unicodedata
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from typing import NamedTuple
from urllib.parse import urlsplit

import httpx

from app.core.errors import validation
from app.settings import settings

DNS_TIMEOUT_SECONDS = 2.0
# Cloud metadata names; they never resolve to a global address we should call.
BLOCKED_HOSTS = frozenset({'metadata.google.internal', 'metadata'})

# Bounded: a silent DNS server can pin at most these threads; extra lookups queue and time out.
_dns_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix='gatehouse-dns')


class Target(NamedTuple):
    url: httpx.URL
    hostname: str  # ASCII (IDNA) host, no brackets
    port: int | None  # explicit port, None for the scheme default


def parse(url: str) -> Target:
    if any(ch.isspace() or unicodedata.category(ch)[0] == 'C' for ch in url):
        raise validation()
    try:
        u = httpx.URL(url)
        s = urlsplit(url)
        s_port = s.port
    except (httpx.InvalidURL, ValueError, UnicodeError):
        raise validation() from None
    if u.scheme not in ('http', 'https') or not u.host or u.userinfo or '@' in s.netloc:
        raise validation()
    if u.port is not None and not 0 < u.port < 65536:
        raise validation()
    default = 443 if u.scheme == 'https' else 80
    if s.hostname != u.host or (s_port or default) != (u.port or default):
        raise validation()
    try:
        hostname = u.raw_host.decode('ascii')
    except UnicodeDecodeError:
        raise validation() from None
    return Target(u, hostname, u.port)


def _lookup(host: str, port: int):
    future = _dns_pool.submit(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    try:
        return future.result(timeout=DNS_TIMEOUT_SECONDS)
    except (FutureTimeout, OSError, UnicodeError):
        future.cancel()
        return None


def resolve(url, *, delivery=False):
    """(target, ip). 400 for anything unsafe or unresolvable; an allowlisted host that
    does not resolve is accepted at registration with ip None."""
    target = parse(url)
    host = target.hostname.lower()
    allowed = host in settings.webhook_allowed_hosts
    if not allowed and host.rstrip('.') in BLOCKED_HOSTS:
        raise validation('Webhook target is not allowed')
    port = target.port or (443 if target.url.scheme == 'https' else 80)
    addresses = _lookup(target.hostname, port)
    if not addresses:
        if allowed and not delivery:
            return target, None
        raise validation()
    ips = []
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address[4][0])
        except ValueError:
            raise validation() from None
        ip = getattr(ip, 'ipv4_mapped', None) or ip
        if not allowed and not ip.is_global:
            raise validation('Webhook target is not allowed')
        ips.append(str(ip))
    return target, ips[0]
