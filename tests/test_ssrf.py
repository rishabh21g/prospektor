import asyncio
import socket
from types import SimpleNamespace

import httpx
import pytest

from prospektor.crawl.browser import BrowserTier
from prospektor.crawl.fetch import Fetcher, GuardedTransport
from prospektor.crawl.ssrf import Guard, Target, UnsafeURLError, is_public

PUBLIC = "93.184.216.34"
URL = "http://smile.com.au/"
REJECTED = [
    "127.0.0.1", "127.8.9.10", "::1",  # loopback
    "10.0.0.5", "172.16.0.1", "172.31.255.254", "192.168.1.1",  # private
    "169.254.169.254", "169.254.0.7", "fe80::1", "fe80::1%eth0",  # link-local, metadata
    "100.64.0.1", "100.127.255.254",  # carrier-grade NAT
    "fc00::1", "fd12:3456::1",  # unique-local
    "::ffff:127.0.0.1", "::ffff:10.0.0.5", "::ffff:169.254.169.254", "64:ff9b::7f00:1",  # IPv4 inside IPv6
    "224.0.0.1", "239.255.255.250", "ff02::1", "ff0e::1",  # multicast
    "0.0.0.0", "0.1.2.3", "::",  # this network
]  # fmt: skip


class FakeResolver:
    """Answers from a table; a list of answers is handed out one call at a time."""

    def __init__(self, table=None, default=(PUBLIC,)):
        self.table = table or {}
        self.default = list(default)
        self.calls = []

    async def __call__(self, host, port):
        self.calls.append(host)
        answer = self.table.get(host, self.default)
        if isinstance(answer, Exception):
            raise answer
        if answer and isinstance(answer[0], list):
            return answer.pop(0) if len(answer) > 1 else answer[0]
        return list(answer)


def check(url, resolver=None, **options):
    return asyncio.run(Guard(resolve=resolver or FakeResolver(), own_addresses=(), **options).check(url))


def guarded_fetcher(handler, resolver):
    guard = Guard(resolve=resolver, own_addresses=())
    transport = GuardedTransport(guard, inner=httpx.MockTransport(handler))
    return Fetcher(client=httpx.AsyncClient(transport=transport), impersonate=False, retry_delay=0, guard=guard)


def redirect(location):
    return httpx.Response(302, headers={"location": location})


# The address check


@pytest.mark.parametrize("ip", REJECTED)
def test_every_non_public_range_is_rejected(ip):
    assert not is_public(ip)
    with pytest.raises(UnsafeURLError):
        check(URL, FakeResolver(default=[ip]))


def test_public_addresses_pass_and_the_first_is_the_one_to_connect_to():
    assert is_public(PUBLIC) and is_public("2606:4700::1111")
    target = check("https://smile.com.au/contact", FakeResolver(default=[PUBLIC, "2606:4700::1111"]))
    assert target == Target(host="smile.com.au", port=443, address=PUBLIC)


def test_one_private_address_among_public_ones_rejects_the_host():
    with pytest.raises(UnsafeURLError):
        check(URL, FakeResolver(default=[PUBLIC, "10.0.0.5"]))
    with pytest.raises(UnsafeURLError):
        check(URL, FakeResolver(default=[]))


def test_the_servers_own_address_is_rejected(monkeypatch):
    guard = Guard(resolve=FakeResolver(), own_addresses=[PUBLIC])
    with pytest.raises(UnsafeURLError):
        asyncio.run(guard.check(URL))
    monkeypatch.setenv("PROSPEKTOR_OWN_ADDRESSES", f"203.0.113.9, {PUBLIC}")
    with pytest.raises(UnsafeURLError):
        asyncio.run(Guard(resolve=FakeResolver()).check(URL))


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://smile.com.au/", "gopher://smile.com.au/", "data:text/html,hi", "//smile.com.au/"])  # fmt: skip
def test_only_http_and_https(url):
    with pytest.raises(UnsafeURLError):
        check(url)


def test_only_web_ports():
    for port in (80, 443, 8080, 8443):
        assert check(f"http://smile.com.au:{port}/").port == port
    for port in (22, 3000, 5432, 6379):
        with pytest.raises(UnsafeURLError):
            check(f"http://smile.com.au:{port}/")


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "8.8.8.8", "[::1]", "localhost", "LOCALHOST.", "redis", "postgres", "2130706433",
     "api.internal", "printer.local", "app.localhost"],
)  # fmt: skip
def test_ip_literals_and_internal_names_are_rejected_without_resolving(host):
    resolver = FakeResolver()
    with pytest.raises(UnsafeURLError):
        check(f"http://{host}/", resolver)
    assert resolver.calls == []


def test_a_name_that_does_not_resolve_is_an_os_error():
    with pytest.raises(OSError):
        check(URL, FakeResolver({"smile.com.au": socket.gaierror("no such host")}))


# The plain tier


def test_request_goes_to_the_checked_address_under_the_original_name():
    seen = []

    def handler(request):
        seen.append((str(request.url), request.headers["host"], request.extensions["sni_hostname"]))
        return httpx.Response(200, text="<html>Welcome</html>")

    page = asyncio.run(guarded_fetcher(handler, FakeResolver()).get("https://smile.com.au/contact"))
    assert page.ok and page.final_url == "https://smile.com.au/contact"
    assert seen == [(f"https://{PUBLIC}/contact", "smile.com.au", "smile.com.au")]


def test_redirect_to_loopback_is_not_followed():
    hits = []

    def handler(request):
        hits.append(request.headers["host"])
        return redirect("http://127.0.0.1/admin")

    assert asyncio.run(guarded_fetcher(handler, FakeResolver()).get(URL)) is None
    assert hits == ["smile.com.au"]


def test_name_resolving_to_a_private_address_is_unreachable():
    hits = []
    resolver = FakeResolver({"intranet.example.com": ["10.0.0.5"]})

    def handler(request):
        hits.append(request.headers["host"])
        return redirect("http://intranet.example.com/")

    fetcher = guarded_fetcher(handler, resolver)
    assert asyncio.run(fetcher.get("http://intranet.example.com/")) is None and hits == []
    assert asyncio.run(fetcher.get(URL)) is None and hits == ["smile.com.au"]


def test_rebinding_cannot_swap_the_address_after_the_check():
    resolver = FakeResolver({"rebind.example.com": [[PUBLIC], ["127.0.0.1"]]})
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(200, text="<html>Welcome</html>")

    fetcher = guarded_fetcher(handler, resolver)
    # One lookup per request: the address that was checked is the address connected to.
    assert asyncio.run(fetcher.get("http://rebind.example.com/")).ok
    assert resolver.calls == ["rebind.example.com"] and hosts == [PUBLIC]
    # The changed answer is checked in its turn, and refused.
    assert asyncio.run(fetcher.get("http://rebind.example.com/about")) is None
    assert hosts == [PUBLIC]


def test_redirects_are_followed_up_to_five_hops():
    def site(hops):
        def handler(request):
            step = int(request.url.path.strip("/") or 0)
            return redirect(f"/{step + 1}") if step < hops else httpx.Response(200, text="<html>Welcome</html>")

        return handler

    resolver = FakeResolver()
    page = asyncio.run(guarded_fetcher(site(5), resolver).get(URL))
    assert page.ok and page.url == URL and page.final_url == "http://smile.com.au/5"
    assert len(resolver.calls) == 6
    assert asyncio.run(guarded_fetcher(site(6), FakeResolver()).get(URL)) is None


def test_failed_lookup_is_retried_once_then_unreachable():
    resolver = FakeResolver({"smile.com.au": socket.gaierror("no such host")})
    assert asyncio.run(guarded_fetcher(lambda request: httpx.Response(200), resolver).get(URL)) is None
    assert resolver.calls == ["smile.com.au", "smile.com.au"]


def test_default_client_is_guarded():
    async def run():
        fetcher = Fetcher(impersonate=False, retry_delay=0, guard=Guard(resolve=FakeResolver(default=["10.0.0.5"])))
        try:
            return await fetcher.get(URL), await fetcher.get("http://127.0.0.1:8220/")
        finally:
            await fetcher.aclose()

    assert asyncio.run(run()) == (None, None)


# The impersonation tier


class FakeSession:
    """Stands in for curl_cffi's AsyncSession: serves a script and records the pins."""

    script: dict = {}
    pins: list = []
    connects_to: str | None = None

    def __init__(self, curl_options=None):
        FakeSession.pins.extend(next(iter(curl_options.values())))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *error):
        return None

    async def get(self, url, allow_redirects=True, **options):
        assert allow_redirects is False
        status, headers, body = self.script[url]
        address = self.connects_to or self.pins[-1].rsplit(":", 1)[1]
        return SimpleNamespace(status_code=status, headers=headers, content=body, encoding="utf-8", primary_ip=address)


@pytest.fixture
def impersonated(monkeypatch):
    def run(script, resolver=None, connects_to=None):
        FakeSession.script, FakeSession.pins, FakeSession.connects_to = script, [], connects_to
        monkeypatch.setattr("curl_cffi.requests.AsyncSession", FakeSession)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(403)))
        guard = Guard(resolve=resolver or FakeResolver(), own_addresses=())
        return asyncio.run(Fetcher(client=client, retry_delay=0, guard=guard).get(URL))

    return run


def test_impersonated_fetch_is_pinned_and_follows_checked_redirects(impersonated):
    script = {
        URL: (301, {"location": "https://www.smile.com.au/"}, b""),
        "https://www.smile.com.au/": (200, {}, b"<html>Welcome</html>"),
    }
    page = impersonated(script)
    assert page.ok and page.final_url == "https://www.smile.com.au/"
    assert FakeSession.pins == [f"smile.com.au:80:{PUBLIC}", f"www.smile.com.au:443:{PUBLIC}"]


def test_impersonated_redirect_to_an_internal_address_keeps_the_blocked_page(impersonated):
    for location in ("http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/", "http://intranet.example.com/"):
        page = impersonated({URL: (302, {"location": location}, b"")}, FakeResolver({"intranet.example.com": ["10.0.0.5"]}))
        assert page.blocked == "status_403" and len(FakeSession.pins) == 1


def test_impersonated_response_from_an_unchecked_address_is_dropped(impersonated):
    page = impersonated({URL: (200, {}, b"<html>Welcome</html>")}, connects_to="127.0.0.1")
    assert page.blocked == "status_403"


def test_impersonated_fetch_stops_after_five_redirects(impersonated):
    assert impersonated({URL: (302, {"location": URL}, b"")}).blocked == "status_403"
    assert len(FakeSession.pins) == 6


# The browser tier


class FakePage:
    def __init__(self, url):
        self.url = url
        self.main_frame = object()
        self.visited = []

    def on(self, event, handler):
        pass

    async def goto(self, url, wait_until=None):
        self.visited.append(url)

    async def content(self):
        return f"<html><body><p>{'Family dentist. ' * 60}</p></body></html>"

    async def close(self):
        pass


class FakeBrowser:
    def __init__(self, lands_on=URL):
        self.page = FakePage(lands_on)
        self.routes = {}

    async def new_context(self):
        return self

    async def route(self, pattern, handler):
        self.routes["http"] = handler

    async def route_web_socket(self, pattern, handler):
        self.routes["ws"] = handler

    async def new_page(self):
        return self.page

    async def close(self):
        pass

    async def stop(self):
        pass


class FakeRoute:
    def __init__(self, url):
        self.request = SimpleNamespace(url=url)
        self.url = url
        self.outcome = None

    async def continue_(self):
        self.outcome = "continued"

    async def abort(self, reason=None):
        self.outcome = "aborted"

    def connect_to_server(self):
        self.outcome = "continued"

    async def close(self):
        self.outcome = "aborted"


def browser_tier(fake, resolver=None):
    async def launch():
        return fake, fake

    return BrowserTier(launch=launch, guard=Guard(resolve=resolver or FakeResolver(), own_addresses=()))


def test_browser_does_not_open_an_unsafe_url():
    fake = FakeBrowser()
    tier = browser_tier(fake, FakeResolver({"intranet.example.com": ["10.0.0.5"]}))

    async def run():
        return [await tier.get(url) for url in ("http://127.0.0.1/", "http://intranet.example.com/", "file:///etc/passwd")]

    assert asyncio.run(run()) == [None, None, None] and fake.page.visited == []


def test_browser_drops_a_page_that_ended_on_an_internal_address():
    assert asyncio.run(browser_tier(FakeBrowser()).get(URL)).html
    fake = FakeBrowser(lands_on="http://169.254.169.254/latest/meta-data/")
    assert asyncio.run(browser_tier(fake).get(URL)) is None and fake.page.visited == [URL]


def test_browser_screens_every_request_the_page_makes():
    fake = FakeBrowser()
    tier = browser_tier(fake, FakeResolver({"intranet.example.com": ["10.0.0.5"]}))

    async def outcome(kind, url):
        await tier.start()
        route = FakeRoute(url)
        await fake.routes[kind](route)
        return route.outcome

    def run(kind, url):
        return asyncio.run(outcome(kind, url))

    assert run("http", "https://cdn.smile.com.au/app.js") == "continued"
    assert run("http", "http://169.254.169.254/latest/meta-data/") == "aborted"
    assert run("http", "http://intranet.example.com/logo.png") == "aborted"
    assert run("http", "http://localhost:3000/") == "aborted"
    assert run("ws", "wss://live.smile.com.au/socket") == "continued"
    assert run("ws", "ws://127.0.0.1/socket") == "aborted"
    assert run("ws", "ws://intranet.example.com/socket") == "aborted"
