"""Every `PROSPEKTOR_*` variable the `api` service reads, read once at start."""

import base64
import binascii
import re
from ipaddress import IPv4Network, IPv6Network, ip_network
from typing import Annotated, Literal, Self

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from prospektor.core.crypto import KeyRing, KeyRingError

PREFIX = "PROSPEKTOR_"
DEV_ORIGIN = "http://localhost:3220"
MIN_SECRET_BYTES = 32
DEV_COOKIE_NAME = "pk_session"

FEATURES = ("scoring", "verification", "email_finding", "browser_crawl")

CommaList = Annotated[tuple[str, ...], NoDecode]
_EMAIL = re.compile(r"[^@\s,]+@[^@\s,]+\.[^@\s.,]+")
Network = IPv4Network | IPv6Network


class SettingsError(RuntimeError):
    """A required variable is missing or a value is malformed. The process must not start."""


def _split(value: object) -> object:
    if isinstance(value, str):
        return tuple(part.strip() for part in value.split(",") if part.strip())
    return value


class ApiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix=PREFIX, extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"
    api_host: str = "127.0.0.1"
    api_port: int = 8220
    api_workers: int = 2

    database_url: str
    redis_url: str
    db_pool_size: int = 10
    db_max_overflow: int = 10
    # Postgres cancels a request's statement past this, answered `503 unavailable`. 0: no limit.
    db_statement_timeout_ms: int = Field(default=5_000, ge=0)

    public_origin: str | None = None
    secret_key: SecretStr
    credentials_keys: SecretStr
    trusted_proxies: CommaList = ()
    cors_origins: CommaList = ()
    session_cookie_name: str = "__Host-pk_session"
    # False only for local development over plain HTTP; the cookie is then `pk_session`.
    cookie_secure: bool = True

    rl_enabled: bool = True
    json_body_max_bytes: int = 1024 * 1024
    upload_body_max_bytes: int = 10 * 1024 * 1024
    request_timeout_seconds: float = 30
    enrich_sync_seconds: float = 20
    export_sync_rows: int = 10_000
    bulk_selection_max: int = 10_000
    sse_max_streams: int = 500

    # What `GET /meta` reports. The flags are set at deploy; the API holds no provider key.
    features: CommaList = ()
    signup_mode: Literal["open", "invite_only", "closed"] = "open"
    signup_credits: int = Field(default=500, ge=0)
    email_mode: Literal["off", "log", "smtp"] = "off"
    require_email_verification: bool | None = None

    # Who may use `/admin/*`: verified addresses, set at deploy and nowhere else.
    platform_admins: CommaList = ()
    platform_admin_max_grant: int = Field(default=100_000, ge=1)

    _split_lists = field_validator(
        "trusted_proxies", "cors_origins", "features", "platform_admins", mode="before"
    )(_split)

    @field_validator("platform_admins")
    @classmethod
    def _addresses(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(address.lower() for address in value)
        wrong = [address for address in cleaned if not _EMAIL.fullmatch(address)]
        if wrong:
            raise ValueError(f"not email addresses: {wrong}")
        return cleaned

    @field_validator("trusted_proxies")
    @classmethod
    def _networks(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for cidr in value:
            ip_network(cidr, strict=False)
        return value

    @field_validator("features")
    @classmethod
    def _known_features(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        unknown = sorted(set(value) - set(FEATURES))
        if unknown:
            raise ValueError(f"unknown features {unknown}; known: {list(FEATURES)}")
        return value

    @field_validator("secret_key")
    @classmethod
    def _long_enough(cls, value: SecretStr) -> SecretStr:
        if len(_secret_bytes(value.get_secret_value())) < MIN_SECRET_BYTES:
            raise ValueError(f"must be at least {MIN_SECRET_BYTES} random bytes, base64-encoded")
        return value

    @field_validator("credentials_keys")
    @classmethod
    def _parses(cls, value: SecretStr) -> SecretStr:
        try:
            KeyRing.parse(value.get_secret_value())
        except KeyRingError as error:
            raise ValueError(str(error)) from None
        return value

    @model_validator(mode="after")
    def _cookie_rules(self) -> Self:
        if self.cookie_secure:
            return self
        if self.env != "dev":
            raise ValueError("PROSPEKTOR_COOKIE_SECURE=false is allowed only when PROSPEKTOR_ENV=dev")
        if "session_cookie_name" not in self.model_fields_set:
            self.session_cookie_name = DEV_COOKIE_NAME
        elif self.session_cookie_name.startswith(("__Host-", "__Secure-")):
            # A browser refuses a prefixed cookie that is not Secure, so sign-in would silently fail.
            raise ValueError("PROSPEKTOR_SESSION_COOKIE_NAME needs PROSPEKTOR_COOKIE_SECURE=true; use `pk_session`")
        return self

    @model_validator(mode="after")
    def _production_rules(self) -> Self:
        if self.env == "prod":
            if not self.public_origin:
                raise ValueError("PROSPEKTOR_PUBLIC_ORIGIN is required when PROSPEKTOR_ENV=prod")
            if self.email_mode == "log":
                raise ValueError("PROSPEKTOR_EMAIL_MODE=log is refused when PROSPEKTOR_ENV=prod")
        return self

    @property
    def origin(self) -> str:
        """The one origin a browser write may come from."""
        return (self.public_origin or DEV_ORIGIN).rstrip("/")

    @property
    def secret_bytes(self) -> bytes:
        return _secret_bytes(self.secret_key.get_secret_value())

    @property
    def proxy_networks(self) -> tuple[Network, ...]:
        return tuple(ip_network(cidr, strict=False) for cidr in self.trusted_proxies)

    @property
    def email_verification_required(self) -> bool:
        """What `GET /meta` reports and the account services enforce: one value for both."""
        if self.email_mode == "off":
            # No link can be sent, so nothing can be asked of one.
            return False
        if self.require_email_verification is None:
            return self.email_mode == "smtp"
        return self.require_email_verification

    def is_platform_admin(self, email: str, verified: bool) -> bool:
        """Only a verified address counts: with email off, anyone can sign up as any address."""
        return verified and email.strip().lower() in self.platform_admins

    def key_ring(self) -> KeyRing:
        return KeyRing.parse(self.credentials_keys.get_secret_value())


def _secret_bytes(value: str) -> bytes:
    """The key as bytes: base64 when it decodes, the raw text otherwise."""
    try:
        return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return value.encode()


def load_settings() -> ApiSettings:
    """Read the environment, or stop with one message that names each offending variable."""
    try:
        return ApiSettings()  # type: ignore[call-arg]
    except ValidationError as error:
        lines = []
        for problem in error.errors(include_input=False):
            names = [str(part) for part in problem["loc"]]
            variable = f"{PREFIX}{names[0].upper()}" if names else "settings"
            reason = "is required" if problem["type"] == "missing" else problem["msg"]
            lines.append(f"{variable}: {reason}")
        raise SettingsError("The api service cannot start:\n  " + "\n  ".join(lines)) from None
