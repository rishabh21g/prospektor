"""Private-address guard: a URL is fetched only if its host is a public name that
resolves to public addresses.
"""

import asyncio
import ipaddress
import os
import socket
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

MAX_REDIRECTS = 5
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
CRAWL_PORTS = frozenset({80, 443, 8080, 8443})
_DEFAULT_PORTS = {"http": 80, "https": 443}
_INTERNAL_SUFFIXES = (".internal", ".local", ".localhost")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")

Resolver = Callable[[str, int], Awaitable[list[str]]]


class UnsafeURLError(ValueError):
    """The URL is refused before any request is made."""


@dataclass(frozen=True)
class Target:
    host: str
    port: int
    address: str  # the checked address; connect to this one, not to a second DNS answer


async def system_resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


def _unwrap(address: ipaddress.IPv4Address | ipaddress.IPv6Address):
    """The IPv4 address inside an IPv4-mapped or NAT64 IPv6 address: the real destination."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return address.ipv4_mapped
        if address in _NAT64:
            return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return address


def is_public(ip: str) -> bool:
    # is_global, not "not is_private": is_private misses carrier-grade NAT (100.64/10).
    address = _unwrap(ipaddress.ip_address(ip.split("%", 1)[0]))
    return address.is_global and not address.is_multicast


def _is_internal_name(host: str) -> bool:
    """IP literals, single-label names (localhost, compose services) and internal suffixes."""
    name = host.rstrip(".").lower()
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return "." not in name or name.endswith(_INTERNAL_SUFFIXES)


def _own_addresses() -> list[str]:
    return [ip.strip() for ip in os.environ.get("PROSPEKTOR_OWN_ADDRESSES", "").split(",") if ip.strip()]


class Guard:
    def __init__(
        self,
        resolve: Resolver = system_resolve,
        ports: Iterable[int] = CRAWL_PORTS,
        own_addresses: Iterable[str] | None = None,
    ):
        self._resolve = resolve
        self._ports = frozenset(ports)
        own = _own_addresses() if own_addresses is None else own_addresses
        self._own = frozenset(_unwrap(ipaddress.ip_address(ip)) for ip in own)

    def _allowed(self, ip: str) -> bool:
        return is_public(ip) and _unwrap(ipaddress.ip_address(ip.split("%", 1)[0])) not in self._own

    async def check(self, url: str) -> Target:
        """Resolve the host once and return where to connect. Raises UnsafeURLError when
        the URL is refused, and OSError when the name does not resolve."""
        parts = urlsplit(url)
        if parts.scheme not in _DEFAULT_PORTS:
            raise UnsafeURLError(f"unsupported scheme: {parts.scheme!r}")
        host = parts.hostname
        if not host or _is_internal_name(host):
            raise UnsafeURLError(f"internal or missing host: {host!r}")
        port = parts.port or _DEFAULT_PORTS[parts.scheme]
        if port not in self._ports:
            raise UnsafeURLError(f"port {port} is not allowed")
        addresses = await self._resolve(host, port)
        refused = [ip for ip in addresses if not self._allowed(ip)]
        if refused or not addresses:
            raise UnsafeURLError(f"{host} resolves to a non-public address: {refused}")
        return Target(host=host, port=port, address=addresses[0])
