"""Resolve once, validate every address, and return a pinned destination."""
import ipaddress
import socket
from urllib.parse import urlsplit

from app.core.errors import validation
from app.settings import settings


def resolve(url, *, delivery=False):
    try:
        p = urlsplit(url)
        if p.scheme not in ('http', 'https') or not p.hostname or p.username is not None or p.password is not None:
            raise ValueError()
        host = p.hostname
        port = p.port or (443 if p.scheme == 'https' else 80)
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        if delivery:
            raise validation()
        return p, None
    except (ValueError, UnicodeError, OSError):
        raise validation() from None
    ips = []
    for address in addresses:
        ip = ipaddress.ip_address(address[4][0])
        ip = getattr(ip, 'ipv4_mapped', None) or ip
        if host.lower() not in settings.webhook_allowed_hosts and not ip.is_global:
            raise validation('Webhook target is not allowed')
        ips.append(str(ip))
    if not ips:
        raise validation()
    return p, ips[0]
