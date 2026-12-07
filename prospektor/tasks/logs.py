"""Logging for the long-running server processes (the workers and the scheduler)."""

import logging
import os

# httpx logs every request's full URL at INFO: verifier keys travel in the query string, and a
# customer's webhook URL is itself a secret.
QUIET_LOGGERS = ("httpx", "httpcore")


def configure_logging() -> None:
    logging.basicConfig(level=os.environ.get("PROSPEKTOR_LOG_LEVEL", "INFO").upper())
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
