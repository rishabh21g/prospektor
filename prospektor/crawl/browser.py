"""Optional third fetch tier: load the page in a real headless browser.

An ordinary Chromium with default settings, for sites whose bot wall is a passive
JavaScript challenge and for pages that only have content once their scripts run.
It waits for a challenge to resolve by itself and does nothing to get past one that
doesn't: no stealth patches, no CAPTCHA solving, no interaction with the page.

Playwright is an optional extra, so it is imported only when the tier starts.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from prospektor.crawl.detect import block_reason, is_js_shell
from prospektor.crawl.ssrf import Guard

CONCURRENT_PAGES = 3
_POLL_SECONDS = 0.5


@dataclass
class Rendered:
    final_url: str
    status: int
    html: str


async def _launch_chromium():
    from playwright.async_api import async_playwright

    playwright = await async_playwright().start()
    try:
        return playwright, await playwright.chromium.launch(headless=True)
    except BaseException:
        await playwright.stop()
        raise


def _unfinished(html: str) -> bool:
    """Worth waiting on: a challenge page or an unrendered shell. A bare 403 will not change."""
    return block_reason(200, html.encode(errors="replace")) is not None or is_js_shell(html)


class BrowserTier:
    """One shared browser per run, started on first use and capped at a few pages at a time."""

    def __init__(
        self,
        concurrency: int = CONCURRENT_PAGES,
        timeout: float = 30.0,
        settle: float = 12.0,
        launch: Callable[[], Awaitable[tuple]] = _launch_chromium,
        guard: Guard | None = None,
    ):
        self._limit = asyncio.Semaphore(concurrency)
        self._timeout = timeout
        self._settle = settle
        self._launch = launch
        self._guard = guard
        self._starting = asyncio.Lock()
        self._available: bool | None = None
        self._playwright = self._browser = self._context = None

    async def start(self) -> bool:
        """Launch the browser once. False when Playwright or its Chromium is not installed."""
        async with self._starting:
            if self._available is None:
                try:
                    self._playwright, self._browser = await self._launch()
                    self._context = await self._browser.new_context()
                    if self._guard is not None:
                        await self._context.route("**/*", self._screen)
                        await self._context.route_web_socket("**/*", self._screen_socket)
                    self._available = True
                except Exception:
                    self._available = False
                    await self.aclose()
        return self._available

    async def _allowed(self, url: str) -> bool:
        try:
            await self._guard.check(url)
        except (ValueError, OSError):
            return False
        return True

    async def _screen(self, route) -> None:
        """Every request the page makes, sub-resources included, passes the address guard."""
        if await self._allowed(route.request.url):
            await route.continue_()
        else:
            await route.abort("blockedbyclient")

    async def _screen_socket(self, socket) -> None:
        if await self._allowed(socket.url.replace("ws", "http", 1)):
            socket.connect_to_server()
        else:
            await socket.close()

    async def get(self, url: str) -> Rendered | None:
        """The page as the browser ends up showing it. None when it could not be loaded."""
        if not await self.start():
            return None
        async with self._limit:
            try:
                return await asyncio.wait_for(self._render(url), self._timeout)
            except Exception:
                return None

    async def _render(self, url: str) -> Rendered:
        if self._guard is not None:
            await self._guard.check(url)
        page = await self._context.new_page()
        # A challenge that resolves navigates again, so the last document response is the real one.
        statuses: list[int] = []

        def on_response(response) -> None:
            if response.request.is_navigation_request() and response.frame == page.main_frame:
                statuses.append(response.status)

        page.on("response", on_response)
        try:
            await page.goto(url, wait_until="domcontentloaded")
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._settle
            while True:
                try:
                    html = await page.content()
                except Exception:
                    # The page is mid-navigation; look again on the next poll.
                    html = ""
                status = statuses[-1] if statuses else 0
                if (html and not _unfinished(html)) or loop.time() >= deadline:
                    # Interception does not see redirect hops, so the page it ended on is checked too.
                    if self._guard is not None:
                        await self._guard.check(page.url)
                    return Rendered(final_url=page.url, status=status, html=html)
                await asyncio.sleep(_POLL_SECONDS)
        finally:
            with contextlib.suppress(Exception):
                await page.close()

    async def aclose(self) -> None:
        browser, playwright = self._browser, self._playwright
        self._playwright = self._browser = self._context = None
        self._available = False
        # Ctrl-C may already have taken the browser process down; stopping must still finish.
        try:
            if browser is not None:
                with contextlib.suppress(Exception):
                    await browser.close()
        finally:
            if playwright is not None:
                with contextlib.suppress(Exception):
                    await playwright.stop()
