from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from prospektor.core.once import Once
from prospektor.crawl.fetch import Fetcher

USER_AGENT_TOKEN = "Prospektor"


class Robots:
    """Per-host robots.txt rules, fetched once per run."""

    def __init__(self, fetcher: Fetcher):
        self._fetcher = fetcher
        self._rules: Once[str, RobotFileParser | str] = Once()

    async def _load(self, origin: str) -> RobotFileParser | str:
        page = await self._fetcher.get_plain(f"{origin}/robots.txt")
        if page is None:
            return "unreachable"
        # RFC 9309: 5xx means assume disallowed; 4xx means no rules.
        if page.status >= 500:
            return "disallowed"
        if page.status != 200:
            return "allowed"
        parser = RobotFileParser()
        parser.parse(page.html.splitlines())
        return parser

    async def status(self, url: str) -> str:
        """allowed, disallowed, or unreachable when the host did not answer at all."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        rules = await self._rules.get(origin, lambda: self._load(origin))
        if isinstance(rules, str):
            return rules
        return "allowed" if rules.can_fetch(USER_AGENT_TOKEN, url) else "disallowed"

    async def allowed(self, url: str) -> bool:
        return await self.status(url) == "allowed"
