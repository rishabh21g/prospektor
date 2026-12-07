import sqlite3
import time
from pathlib import Path

from prospektor.core.models import SiteResult

CRAWL_TTL_DAYS = 30


class CrawlCache:
    """Crawl results by site URL, so a re-run or an interrupted run skips finished sites."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.execute("CREATE TABLE IF NOT EXISTS crawl (url TEXT PRIMARY KEY, fetched_at REAL, result TEXT)")
        # Kept beside the crawl table, not in it, so entries written by earlier versions load unchanged.
        self._db.execute("CREATE TABLE IF NOT EXISTS browser_tried (url TEXT PRIMARY KEY)")

    def get(
        self,
        url: str,
        max_age_days: float = CRAWL_TTL_DAYS,
        need_text: bool = False,
        retry_blocked: bool = False,
    ) -> SiteResult | None:
        row = self._db.execute("SELECT fetched_at, result FROM crawl WHERE url = ?", (url,)).fetchone()
        if row is None or time.time() - row[0] > max_age_days * 86400:
            return None
        result = SiteResult.model_validate_json(row[1])
        # Entries cached before results carried a date get it from the cache's own timestamp.
        if '"fetched"' not in row[1]:
            result.fetched = time.strftime("%Y-%m-%d", time.gmtime(row[0]))
        # An entry cached before text capture is only stale for a caller that needs the text.
        if need_text and result.status == "ok" and result.text is None:
            return None
        # A block is only final for the tiers that met it: the browser tier gets one try at it.
        if retry_blocked and result.status == "blocked" and not self._browser_tried(url):
            return None
        return result

    def _browser_tried(self, url: str) -> bool:
        return self._db.execute("SELECT 1 FROM browser_tried WHERE url = ?", (url,)).fetchone() is not None

    def put(self, result: SiteResult, browser: bool = False) -> None:
        """Store a result. browser records that the browser tier was available when it was crawled."""
        self._db.execute("DELETE FROM browser_tried WHERE url = ?", (result.url,))
        if browser:
            self._db.execute("INSERT INTO browser_tried VALUES (?)", (result.url,))
        self._db.execute(
            "INSERT OR REPLACE INTO crawl VALUES (?, ?, ?)", (result.url, time.time(), result.model_dump_json())
        )
        self._db.commit()

    def close(self) -> None:
        self._db.close()
