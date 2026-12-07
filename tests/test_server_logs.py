"""The workers' and the scheduler's logs never carry a request URL: keys and webhook URLs are secrets."""

import logging

import httpx
import pytest

from prospektor.tasks.logs import QUIET_LOGGERS, configure_logging


@pytest.fixture
def quiet_loggers_restored():
    levels = {name: logging.getLogger(name).level for name in QUIET_LOGGERS}
    yield
    for name, level in levels.items():
        logging.getLogger(name).setLevel(level)


def test_a_verifier_key_in_a_query_string_is_not_logged(monkeypatch, caplog, quiet_loggers_restored):
    monkeypatch.setenv("PROSPEKTOR_LOG_LEVEL", "INFO")
    configure_logging()
    caplog.set_level(logging.INFO)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"result": "ok"}))
    with httpx.Client(transport=transport) as client:
        client.get("https://api.millionverifier.com/api/v3/", params={"api": "mv-secret-key", "email": "a@b.com"})
    assert "mv-secret-key" not in caplog.text
