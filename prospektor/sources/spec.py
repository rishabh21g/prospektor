"""The static declaration every connector carries."""

from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

# Connector names. They are stored values in `lead_sources.source`.
SOURCE_NAMES = frozenset(
    {
        "overture", "foursquare_os", "alltheplaces", "brreg", "sirene", "companies_house", "site_crawl",
        "google_places", "foursquare_api", "icypeas", "millionverifier", "apollo", "prospeo",
    }
)  # fmt: skip

# The sources called with an org's own credential: what they return stays with that org.
ORG_SCOPED_SOURCES = frozenset({"google_places", "foursquare_api", "apollo", "prospeo"})

DataScope = Literal["shared", "org"]


class Capability(StrEnum):
    DISCOVER = "discover"
    LEGAL_ENTITY = "legal_entity"
    ENRICH_PLACE = "enrich_place"
    FIND_EMAIL = "find_email"
    VERIFY_EMAIL = "verify_email"


class Provides(StrEnum):
    PHONE = "phone"
    WEBSITE = "website"
    EMAIL = "email"
    SOCIALS = "socials"
    COORDINATES = "coordinates"
    CLOSURE = "closure"
    BRAND = "brand"
    FIRMOGRAPHICS = "firmographics"


class CostModel(BaseModel, frozen=True):
    unit: Literal["none", "request", "place", "lookup"] = "none"
    usd_per_1000: Decimal | None = None  # None when free or unknown; never guessed
    free_per_month: int | None = None
    billed_to: Literal["nobody", "platform", "org"] = "nobody"
    source_url: str | None = None


class RateLimit(BaseModel, frozen=True):
    requests_per_second: float
    concurrency: int
    bucket: Literal["platform", "credential"]


class CredentialSpec(BaseModel, frozen=True):
    scope: Literal["none", "platform", "org"] = "none"
    # Platform scope: the deployment's key. Org scope: an optional deployment-wide fallback, used for
    # an organisation that stored no key of its own.
    env_var: str | None = None
    env_aliases: tuple[str, ...] = ()  # other names the same key is read under (unprefixed names need none)
    provider: str | None = None  # org scope: the `connections.provider` value


class Licence(BaseModel, frozen=True):
    name: str
    url: str
    attribution: str | None = None  # text that must be shown; None when not required
    # "unconfirmed": the terms neither grant resale nor rule it out, so the source ships switched off.
    resale: Literal["allowed", "org_only", "customer_risk", "unconfirmed"] = "allowed"


class SourceSpec(BaseModel, frozen=True):
    name: str
    kind: Literal["bulk", "live"]
    capabilities: frozenset[Capability]
    provides: frozenset[Provides] = frozenset()
    countries: frozenset[str] | None = None  # None = worldwide
    credential: CredentialSpec = CredentialSpec()
    cost: CostModel = CostModel()
    rate_limit: RateLimit | None = None  # None for bulk
    timeout_s: float = 30.0
    licence: Licence
    data_scope: DataScope
    default_enabled: bool = False
    acknowledgement: str | None = None
    verified: bool = True  # False: built to the documented format, never run against the real source


def spec_problems(spec: SourceSpec) -> list[str]:
    """Why a declaration contradicts itself or the source rules. Empty when it is sound."""
    problems = []
    if spec.name not in SOURCE_NAMES:
        problems.append(f"{spec.name!r} is not a source name this build knows")
    if not spec.capabilities:
        problems.append("no capability declared")
    scope = spec.credential.scope
    if spec.kind == "bulk" and spec.data_scope != "shared":
        problems.append("a bulk source feeds the shared lake, so its data scope must be shared")
    if spec.kind == "bulk" and spec.rate_limit is not None:
        problems.append("a bulk source has no rate limit")
    if scope == "org" and spec.default_enabled:
        problems.append("an org-credential source is never on by default")
    if (scope == "org") != (spec.data_scope == "org"):
        problems.append("data obtained with an org credential is org-scoped, and nothing else is")
    if scope == "platform" and not (spec.credential.env_var or "").startswith("PROSPEKTOR_"):
        problems.append("a platform credential names a PROSPEKTOR_ environment variable")
    if scope == "org" and spec.credential.env_var and not spec.credential.env_var.startswith("PROSPEKTOR_"):
        problems.append("an org credential's deployment fallback names a PROSPEKTOR_ environment variable")
    if scope == "org" and not spec.credential.provider:
        problems.append("an org credential names its connections.provider")
    if spec.cost.billed_to == "org" and scope != "org":
        problems.append("only an org-credential source bills the org")
    return problems
