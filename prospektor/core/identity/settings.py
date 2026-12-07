"""What the account services read from the environment and from the deployment."""

from dataclasses import dataclass
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_ORIGIN = "http://localhost:3220"


class IdentitySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROSPEKTOR_", env_ignore_empty=True, extra="ignore")

    session_idle_days: int = Field(default=14, ge=1)
    session_absolute_days: int = Field(default=30, ge=1)
    session_rotate_hours: int = Field(default=24, ge=1)
    session_rotate_grace_seconds: int = Field(default=60, ge=0)
    reauth_minutes: int = Field(default=15, ge=0)

    argon2_memory_kib: int = Field(default=19456, ge=8)
    argon2_time_cost: int = Field(default=2, ge=1)
    argon2_parallelism: int = Field(default=1, ge=1)
    argon2_concurrency: int = Field(default=4, ge=1)
    argon2_wait_seconds: float = Field(default=5, gt=0)

    invite_days: int = Field(default=7, ge=1)

    @property
    def cookie_max_age(self) -> int:
        return self.session_absolute_days * 86400


@dataclass(frozen=True)
class Deployment:
    """The switches the `api` settings own, handed over so both read one value."""

    origin: str = DEV_ORIGIN
    signup_mode: Literal["open", "invite_only", "closed"] = "open"
    signup_credits: int = 500
    email_mode: Literal["off", "log", "smtp"] = "off"
    verification_required: bool = False
