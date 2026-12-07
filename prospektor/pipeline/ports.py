"""What the stages need from the outside, as Protocols.

Local mode backs them with memory and the CLI's files under $PROSPEKTOR_HOME (`local_ports.py`); the
workers back them with Postgres. Stage code only ever sees these.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from prospektor.core.models import BBox, Contact, IcpSignals, Lead, MailProfile, SiteResult
from prospektor.pipeline.events import Event
from prospektor.pipeline.models import Checked, Place


class LeadStore(Protocol):
    """A search's leads. Every write is keyed by (search_id, lead_id) and replaces, so a repeat is harmless.

    Contacts carry their own provenance (`source`, `fetched`, `page`), which an implementation stores with them.
    """

    async def add(self, search_id: str, leads: list[Lead]) -> list[str]:
        """Store new leads in the given order. A lead already stored is left exactly as it is.

        Returns the id each lead is stored under, in the same order. Every other call takes that
        id, which a store may issue itself (Postgres maps a source record id to a `lead_` id).
        """
        ...

    async def get(self, search_id: str, lead_id: str) -> Lead | None: ...

    async def list(self, search_id: str) -> list[Lead]:
        """Every lead of the search, in position order."""
        ...

    async def set_contacts(
        self,
        search_id: str,
        lead_id: str,
        *,
        phones: list[Contact],
        emails: list[Contact],
        crawl_status: str | None,
        site_text: str | None,
    ) -> None:
        """Written by merge only: the lead's contacts after its site was folded in."""
        ...

    async def set_emails(self, search_id: str, lead_id: str, emails: list[Contact]) -> None:
        """Written by enrich: the MX and verification answers on these addresses.

        It adds and removes no address, so it cannot undo a merge that ran since the lead was read.
        """
        ...

    async def add_emails(self, search_id: str, lead_id: str, emails: list[Contact]) -> None:
        """Written by enrich: addresses a finder returned, after the lead's own. One already stored
        from the same source is left as it is."""
        ...

    async def add_enrichment(
        self,
        search_id: str,
        lead_id: str,
        source: str,
        *,
        connection_id: str,
        record_id: str,
        phones: list[Contact],
        emails: list[Contact],
        attributes: dict[str, Any],
    ) -> None:
        """Written by enrich: what a customer-key provider returned for the lead, stored under that
        source and the organisation's connection, after the lead's own values. A repeat changes nothing."""
        ...

    async def enriched_by(self, search_id: str, lead_id: str) -> set[str]:
        """The customer-key sources that already answered for this lead."""
        ...

    async def remove_emails(self, search_id: str, lead_id: str, values: list[str]) -> None:
        """Written by finalize (only_verified): the addresses the verifier did not accept."""
        ...

    async def set_mail(self, search_id: str, lead_id: str, mail: MailProfile) -> None:
        """Written by enrich: who runs the mail of the lead's domain."""
        ...

    async def set_website(
        self, search_id: str, lead_id: str, *, website: str, domain: str | None, source: str, method: str, confidence: float
    ) -> bool:
        """Written by the website stage: the site a search provider (`source`) found for a lead that
        had none. False, with nothing written, when the lead has a website already."""
        ...

    async def set_score(
        self,
        search_id: str,
        lead_id: str,
        *,
        score: int,
        reasons: list[str] | None,
        signals: IcpSignals | None,
        model: str | None = None,
    ) -> None: ...

    async def set_opener(self, search_id: str, lead_id: str, *, angle: str | None, opener: str | None) -> None: ...

    async def set_order(self, search_id: str, lead_ids: list[str]) -> None:
        """The final position of every lead."""
        ...


class SiteCache(Protocol):
    """Crawl results by site URL, shared by every search. The crawl stage is its only writer."""

    async def get(self, url: str, *, need_text: bool = False, retry_blocked: bool = False) -> SiteResult | None:
        """A fresh result, or None. need_text and retry_blocked make an otherwise fresh row stale
        (`core.store.CrawlCache.get` is the reference)."""
        ...

    async def put(self, result: SiteResult, *, browser: bool = False) -> None:
        """browser records that the browser tier was available for this crawl."""
        ...


class VerificationCache(Protocol):
    async def get(self, email: str) -> str | None: ...

    async def put(self, email: str, provider: str, status: str) -> None: ...


class GeocodeCache(Protocol):
    """Geocoded place names, keyed by `geocode.cache_key(query)`."""

    async def get(self, key: str) -> Place | None: ...

    async def put(self, key: str, place: Place) -> None: ...


class Scratch(Protocol):
    """Per-search working data that resolve computes once and merge reads per lead."""

    async def save_postcodes(self, search_id: str, places: dict[str, set[str]]) -> None: ...

    async def postcodes(self, search_id: str) -> dict[str, set[str]]:
        """Squashed locality name -> its postcodes; empty when none were saved."""
        ...


class Events(Protocol):
    async def emit(self, search_id: str, event: Event) -> None: ...


class SuppressionList(Protocol):
    """The entries that apply to this search, already loaded. `core.suppression.Suppression` is one."""

    def blocks_site(self, url: str | None) -> bool: ...

    def blocks_email(self, email: str) -> bool: ...


class Places(Protocol):
    """Where resolve gets its candidates. Blocking calls; the stages run them off the event loop.

    Local mode reads one Overture extract. The lake and the connector framework replace it behind
    this seam.
    """

    source: str

    def release(self) -> str:
        """The release a new search pins."""
        ...

    def is_local(self, bbox: BBox, release: str) -> bool:
        """False when reading this region means downloading it first."""
        ...

    def vocabulary(self, bbox: BBox, release: str) -> set[str]:
        """Every category name present in the region."""
        ...

    def candidates(self, bbox: BBox, release: str, categories: list[str], min_confidence: float) -> list[Lead]: ...

    def place_postcodes(self, bbox: BBox, release: str) -> dict[str, set[str]]: ...


class EmailChecks(Protocol):
    """Verification answers, cache first. `verification.EmailChecker` is the implementation."""

    rejected: list[str]  # why the verifier refused the account, once it has

    async def check(self, address: str) -> Checked: ...


@dataclass(frozen=True)
class Finds:
    """What a finder knows for a domain. `checked` is the day the provider was asked, not the day a cache was read."""

    emails: list[str]
    checked: date


class EmailFinds(Protocol):
    """A platform-key finder's addresses for a domain, cache first. `finding.DomainFinder` is the implementation."""

    name: str  # the connector name the addresses are stored under
    guessed: bool  # True: built from a pattern, not known to a provider, so only a verifier's `ok` attaches one

    async def find(self, domain: str) -> Finds | None:
        """None when the provider gave no answer: the step is skipped for the lead, at no charge."""
        ...


# The budget gate: take `units` of a metric from the search's reservation, or nothing.
Claim = Callable[[str, int], Awaitable[bool]]


@dataclass(frozen=True)
class AiSteps:
    """The model client with the scoring and opener functions (`score_leads`, `suggest_outreach`)."""

    client: Any
    score: Callable[..., Awaitable[tuple[list[Lead], Any]]]
    outreach: Callable[..., Awaitable[tuple[list[Lead], Any]]]


@dataclass(frozen=True)
class Ports:
    """Everything a stage may touch. A worker fills only what its role is allowed to reach."""

    leads: LeadStore
    sites: SiteCache
    geocodes: GeocodeCache
    places: Places
    suppression: SuppressionList
    scratch: Scratch
    events: Events
    check_mx: Callable[[str], Awaitable[bool | None]]
    # A domain's mail profile from DNS; None answers "unknown". Not set: the profile is not looked up.
    mail_profile: Callable[[str], Awaitable[MailProfile | None]] | None = None
    emails: EmailChecks | None = None  # None when verification was not asked for
    ai: AiSteps | None = None  # None when scoring was not asked for
    # One finder, or several in the order they are asked (`pipeline.chain`). None when no finder is
    # registered, or finding was not asked for.
    finder: EmailFinds | tuple[EmailFinds, ...] | None = None
    claim: Claim | None = None  # None where there are no credits (local mode): every paid step may run
    # The organisation's own providers named by the search (`stages.customer_enrich.PlaceEnricher`), each
    # bound to its credential and caps. Empty: the customer-key step is left out.
    enrichers: tuple[Any, ...] = ()
