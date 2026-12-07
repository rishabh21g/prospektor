"""The client's address. `X-Forwarded-For` is believed only from a trusted proxy."""

from collections.abc import Sequence
from ipaddress import (
    IPv4Address,
    IPv4Network,
    IPv6Address,
    IPv6Network,
    ip_address,
    ip_network,
)

from prospektor.interfaces.api_v2.middleware.asgi import (
    App,
    Receive,
    Scope,
    Send,
    headers_of,
    is_http,
    resources_of,
    state_of,
)

UNKNOWN = "unknown"
Address = IPv4Address | IPv6Address
Network = IPv4Network | IPv6Network


def _parse(text: str) -> Address | None:
    text = text.strip()
    if text.startswith("["):
        text = text[1:].partition("]")[0]
    try:
        address = ip_address(text)
    except ValueError:
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _trusted(address: Address, proxies: Sequence[Network]) -> bool:
    return any(address.version == network.version and address in network for network in proxies)


def client_address(peer: str | None, forwarded_for: str | None, proxies: Sequence[Network]) -> str:
    """Walk the chain from our side outwards; the first hop that is not one of our proxies is the client.

    Anything left of that hop was written by the client and is ignored.
    """
    current = _parse(peer or "")
    if current is None:
        return peer or UNKNOWN
    hops = [hop for hop in (forwarded_for or "").split(",") if hop.strip()]
    while hops and _trusted(current, proxies):
        previous = _parse(hops.pop())
        if previous is None:
            break
        current = previous
    return str(current)


def rate_subject(address: str) -> str:
    """What an address-keyed limit counts: the address, or its /64 for IPv6."""
    parsed = _parse(address)
    if isinstance(parsed, IPv6Address):
        return str(ip_network(f"{parsed}/64", strict=False))
    return str(parsed) if parsed else address


class ClientAddressMiddleware:
    def __init__(self, app: App):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if is_http(scope):
            client = scope.get("client")
            state_of(scope)["client_addr"] = client_address(
                client[0] if client else None,
                headers_of(scope).get("x-forwarded-for"),
                resources_of(scope).settings.proxy_networks,
            )
        await self.app(scope, receive, send)
