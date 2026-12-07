from datetime import date

from pydantic import BaseModel, Field


def _today() -> str:
    return date.today().isoformat()


class BBox(BaseModel, frozen=True):
    west: float
    south: float
    east: float
    north: float


class Region(BaseModel):
    name: str
    lat: float
    lng: float
    bbox: BBox
    radius_km: float | None = None


class Contact(BaseModel):
    """A phone number or email address, with where it came from."""

    value: str
    source: str = "overture"  # "overture" or "crawl"
    page: str | None = None  # page the value was found on
    confirmed: bool = False  # an Overture value that was also seen on the site
    kind: str | None = None  # emails only: generic | personal | other
    mx: bool | None = None  # emails only: the domain accepts mail
    # emails only: the verifier's answer, ok | catch_all | invalid | disposable | unknown; None when not asked
    verification: str | None = None
    verified_by: str | None = None  # emails only: the verifier that gave that answer, when it was asked now
    # ISO date the value was obtained: the crawl for crawled or site-confirmed values, else the Overture release
    fetched: str | None = None


class MailProfile(BaseModel, frozen=True):
    """Who runs a domain's mail, as its public DNS says (`prospektor/crawl/mail_infra.py`)."""

    provider: str  # google | microsoft | other | none (the domain takes no mail)
    provider_name: str | None = None  # "Google Workspace", "Mimecast", or the operator's domain
    spf: bool = False
    dmarc: str | None = None  # none | quarantine | reject; None when no policy is published
    sender: str | None = None  # the sending platform named in SPF, e.g. "SendGrid"


class IcpSignals(BaseModel):
    """Facts the scorer read off the business's own site. None means the site does not say."""

    services: list[str] = []
    online_booking: bool | None = None
    multi_location: bool | None = None
    size: str | None = None  # e.g. "solo practitioner", "6 dentists"
    other: list[str] = []


class SourceRecord(BaseModel, frozen=True):
    """One source record a lead was built from: what becomes a `lead_sources` row."""

    source: str
    record_id: str
    release: str | None = None
    org_scoped: bool = False  # fetched with the org's own key
    match_rule: str | None = None
    match_score: float | None = None
    # The org-scoped source without which this record would not be part of the lead; purged with it.
    via_source: str | None = None

    @property
    def borrowed(self) -> bool:
        return self.org_scoped or self.via_source is not None


class Lead(BaseModel):
    id: str
    name: str
    category: str | None = None
    address: str | None = None
    locality: str | None = None
    postcode: str | None = None
    region: str | None = None
    country: str | None = None
    lat: float
    lng: float
    website: str | None = None
    # Registered domain used for dedupe; None for shared hosts such as facebook.com.
    domain: str | None = None
    phones: list[Contact] = []
    emails: list[Contact] = []
    socials: list[str] = []
    confidence: float = 0.0
    source: str = "overture"
    crawl_status: str | None = None  # ok | blocked | robots | error | None when not crawled
    # Visible-text excerpt of the crawled pages; None when not crawled or crawled before text was kept.
    # Working input for scoring; never exported.
    site_text: str | None = Field(default=None, exclude=True)
    # Provenance for storage, set by entity resolution; never exported. `records` is every member
    # record; `website_source` is who supplied `website`, when that is not the lead's own source.
    records: list[SourceRecord] = Field(default=[], exclude=True)
    website_source: str | None = Field(default=None, exclude=True)
    # The mail set-up of the lead's own domain; None when it has none or DNS was not asked.
    mail: MailProfile | None = None
    icp_score: int | None = None  # 0-100; None when not scored
    icp_reasons: list[str] | None = None
    icp_signals: IcpSignals | None = None
    outreach_angle: str | None = None
    outreach_opener: str | None = None


def borrowed(lead: Lead) -> bool:
    """True when the lead exists only through org-scoped sources: nothing of it survives their purge."""
    return bool(lead.records) and all(record.borrowed for record in lead.records)


class Found(BaseModel):
    """A raw value seen on a page, with the JSON-LD context that ties it to a branch."""

    value: str
    page: str
    method: str  # jsonld | mailto | cfemail | text | tel
    near_phones: list[str] = []
    near_postcode: str | None = None


class SiteResult(BaseModel):
    url: str
    status: str  # ok | blocked | robots | error
    emails: list[Found] = []
    phones: list[Found] = []
    pages: int = 0
    # None on results cached before text capture existed; "" when the pages had no visible text.
    text: str | None = None
    # ISO date of the crawl. Stamped on creation and kept in the crawl cache with the rest of the result;
    # results cached before this field existed load with the date of the run that reads them.
    fetched: str = Field(default_factory=_today)


class SearchResult(BaseModel):
    region: Region
    categories: list[str]
    found: int
    leads: list[Lead]
    emails_before_crawl: int = 0
    phones_before_crawl: int = 0
    crawl_statuses: dict[str, int] = {}
    scored: int = 0
    openers: int = 0
    ai_failed: int = 0
    ai_cost_usd: float = 0.0
    verified: int = 0  # addresses sent to the verifier in this run
    verified_cached: int = 0  # addresses answered from the verification cache
    verify_failed: int = 0  # lookups that failed and were marked unknown
