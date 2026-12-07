"""Delivery of account links. The flows never differ by mode; only this does."""

import logging
from typing import Literal, Protocol

from pydantic import BaseModel

logger = logging.getLogger(__name__)

Template = Literal["verify_email", "reset_password", "invite"]


class Mail(BaseModel, frozen=True):
    template: Template
    to: str
    link: str


class Mailer(Protocol):
    async def send(self, mail: Mail) -> None: ...


class NullMailer:
    """Mode `off`, the first build: nothing is sent. An operator or the inviter passes the link on."""

    async def send(self, mail: Mail) -> None:
        return None


class LogMailer:
    """Mode `log`, local development only: the link goes to the log, where a developer can follow it."""

    async def send(self, mail: Mail) -> None:
        logger.info("Mail %s to %s: %s", mail.template, mail.to, mail.link)


class MemoryMailer:
    """Keeps what was sent, for tests."""

    def __init__(self) -> None:
        self.sent: list[Mail] = []

    async def send(self, mail: Mail) -> None:
        self.sent.append(mail)


def mailer_for(mode: str) -> Mailer:
    if mode == "off":
        return NullMailer()
    if mode == "log":
        return LogMailer()
    raise NotImplementedError(
        "PROSPEKTOR_EMAIL_MODE=smtp is not built: no transactional email provider is chosen."
    )
