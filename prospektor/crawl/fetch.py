"""Page fetcher: plain HTTP first, browser impersonation if that is blocked, and
optionally a real headless browser if both are blocked or the page is a JavaScript shell.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx

from prospektor.core.once import Once
from prospektor.crawl.browser import BrowserTier
from prospektor.crawl.detect import block_reason, is_js_shell
from prospektor.crawl.ssrf import MAX_REDIRECTS, REDIRECT_STATUSES, Guard, UnsafeURLError

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
_MAX_BODY_BYTES = 2_000_000
_CONNECT_TIMEOUT = 5.0


@dataclass
class Page:
    url: str
    final_url: str
    status: int
    html: str
    blocked: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == 200 and not self.blocked


class GuardedTransport(httpx.AsyncBaseTransport):
    """Checks the host of every request and connects to the address that passed the check."""

    def __init__(self, guard: Guard, inner: httpx.AsyncBaseTransport | None = None):
        self._guard = guard
        # No keep-alive: connections are pooled by address, and two sites can share an address.
        self._inner = inner or httpx.AsyncHTTPTransport(limits=httpx.Limits(max_keepalive_connections=0))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            target = await self._guard.check(str(request.url))
        except OSError as error:
            raise httpx.ConnectError(str(error)) from error
        # The Host header is already set from the name; TLS is told the name here.
        request.url = request.url.copy_with(host=target.address)
        request.extensions = {**request.extensions, "sni_hostname": target.host}
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def guarded_client(guard: Guard, timeout: float = 10.0) -> httpx.AsyncClient:
    """The client a Fetcher makes for itself. A worker makes one and shares it between its fetchers."""
    return httpx.AsyncClient(
        transport=GuardedTransport(guard),
        headers=_HEADERS,
        timeout=httpx.Timeout(timeout, connect=min(timeout, _CONNECT_TIMEOUT)),
    )


class Fetcher:
    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        impersonate: bool = True,
        timeout: float = 10.0,
        retry_delay: float = 2.0,
        browser: bool | BrowserTier = False,
        guard: Guard | None = None,
        before_request: Callable[[str], Awaitable[None]] | None = None,
    ):
        """before_request is awaited with the URL ahead of every request of the plain and
        impersonation tiers, redirects and robots.txt included: the per-domain gate."""
        self._guard = guard or Guard()
        # A client passed in brings its own transport; the default one is guarded.
        self._client = client or guarded_client(self._guard, timeout)
        self._before_request = before_request
        self._impersonate = impersonate
        self._timeout = timeout
        self._retry_delay = retry_delay
        self._browser = BrowserTier(guard=self._guard) if browser is True else browser or None
        self._pages: Once[str, Page | None] = Once()

    @property
    def wants_browser(self) -> bool:
        return self._browser is not None

    async def browser_ready(self) -> bool:
        """Whether the browser tier is enabled and its browser could be started."""
        return self._browser is not None and await self._browser.start()

    async def _follow(self, url: str, send: Callable[[str], Awaitable]) -> Page | None:
        """Follow redirects by hand so that every hop is checked. None when there are too many."""
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            response = await send(current)
            location = response.headers.get("location")
            if response.status_code not in REDIRECT_STATUSES or not location:
                body = response.content[:_MAX_BODY_BYTES]
                return Page(
                    url=url,
                    final_url=current,
                    status=response.status_code,
                    html=body.decode(response.encoding or "utf-8", errors="replace"),
                    blocked=block_reason(response.status_code, body),
                )
            current = urljoin(current, location)
        return None

    async def _send_plain(self, url: str) -> httpx.Response:
        if self._before_request:
            await self._before_request(url)
        return await self._client.get(url, follow_redirects=False)

    async def get_plain(self, url: str, retry: bool = True) -> Page | None:
        """One plain GET. None on a network error (dead domain, timeout, bad TLS) or an unsafe URL."""
        try:
            return await asyncio.wait_for(self._follow(url, self._send_plain), self._timeout * 2)
        except httpx.ConnectError:
            # DNS lookups fail spuriously under load, so a connect error gets one more try.
            if not retry:
                return None
            await asyncio.sleep(self._retry_delay)
            return await self.get_plain(url, retry=False)
        except (TimeoutError, httpx.HTTPError, ValueError):
            return None

    async def _send_impersonated(self, url: str):
        from curl_cffi import CurlOpt
        from curl_cffi.requests import AsyncSession

        if self._before_request:
            await self._before_request(url)
        target = await self._guard.check(url)
        address = f"[{target.address}]" if ":" in target.address else target.address
        pin = {CurlOpt.RESOLVE: [f"{target.host}:{target.port}:{address}"]}
        async with AsyncSession(curl_options=pin) as session:
            response = await session.get(url, impersonate="chrome", timeout=self._timeout, allow_redirects=False)
        # The pin is matched on curl's own spelling of the host; a miss must not pass silently.
        if response.primary_ip != target.address:
            raise UnsafeURLError(f"{target.host} was fetched from an unchecked address")
        return response

    async def _get_impersonated(self, url: str) -> Page | None:
        from curl_cffi.requests import RequestsError

        try:
            return await asyncio.wait_for(self._follow(url, self._send_impersonated), self._timeout * 2)
        except (TimeoutError, RequestsError, OSError, ValueError):
            return None

    async def _get_rendered(self, url: str, page: Page) -> Page:
        rendered = await self._browser.get(url)
        if rendered is None:
            return page
        body = rendered.html[:_MAX_BODY_BYTES]
        loaded = Page(
            url=url,
            final_url=rendered.final_url,
            status=rendered.status,
            html=body,
            blocked=block_reason(rendered.status, body.encode(errors="replace")),
        )
        # A page that was readable before is only replaced by one that still is.
        return loaded if page.blocked or loaded.ok else page

    async def _fetch(self, url: str) -> Page | None:
        page = await self.get_plain(url)
        if page is not None and page.blocked and self._impersonate:
            page = await self._get_impersonated(url) or page
        if page is not None and self._browser is not None and (page.blocked or (page.ok and is_js_shell(page.html))):
            page = await self._get_rendered(url, page)
        return page

    async def get(self, url: str) -> Page | None:
        """Fetch a page, escalating a tier at a time while the response is blocked.

        A URL is fetched once per run, also when several callers ask for it at the same time.
        """
        return await self._pages.get(url, lambda: self._fetch(url))

    async def aclose(self) -> None:
        try:
            await self._client.aclose()
        finally:
            if self._browser is not None:
                await self._browser.aclose()
