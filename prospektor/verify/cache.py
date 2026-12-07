import sqlite3
import time
from pathlib import Path

VERIFY_TTL_DAYS = 30
FILE_NAME = "verify.sqlite"


class VerifyCache:
    """Verifier answers by email address, so a re-run does not pay for the same address twice."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS verify (email TEXT PRIMARY KEY, provider TEXT, status TEXT, checked_at REAL)"
        )

    def get(self, email: str, max_age_days: float = VERIFY_TTL_DAYS) -> str | None:
        row = self._db.execute("SELECT status, checked_at FROM verify WHERE email = ?", (email,)).fetchone()
        if row is None or time.time() - row[1] > max_age_days * 86400:
            return None
        return row[0]

    def put(self, email: str, provider: str, status: str) -> None:
        self._db.execute("INSERT OR REPLACE INTO verify VALUES (?, ?, ?, ?)", (email, provider, status, time.time()))
        self._db.commit()

    def close(self) -> None:
        self._db.close()
