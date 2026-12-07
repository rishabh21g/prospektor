"""The normalised place record every connector maps into."""

from datetime import date
from typing import Literal

from pydantic import BaseModel

from prospektor.sources.errors import OrgScopedData
from prospektor.sources.spec import DataScope

RecordKind = Literal["storefront", "establishment", "legal_unit"]
GeoPrecision = Literal["point", "address", "postcode", "locality", "none"]
OperatingStatus = Literal["open", "temporarily_closed", "permanently_closed", "unknown"]


class ContactValue(BaseModel):
    value: str  # phone in E.164, email lowercased, URL with scheme
    source: str
    fetched_at: date  # release date for bulk sources, call time for live ones
    page_url: str | None = None  # where the value was read: a crawled page, or a store locator
    upstream: str | None = None  # the dataset inside an aggregator
    kind: str | None = None  # emails: generic | personal | other


class Address(BaseModel):
    freeform: str | None = None
    street: str | None = None
    house_number: str | None = None
    locality: str | None = None
    region: str | None = None
    postcode: str | None = None
    country: str  # ISO 3166-1 alpha-2


class LegalEntity(BaseModel):
    scheme: Literal["no_orgnr", "fr_siren", "fr_siret", "gb_crn"]
    id: str
    legal_name: str | None = None
    legal_form: str | None = None
    status: Literal["active", "dissolved", "insolvent", "unknown"] = "unknown"
    registered_on: date | None = None
    industry_codes: list[str] = []
    parent_id: str | None = None


class PlaceRecord(BaseModel):
    source: str
    source_record_id: str
    release: str | None = None  # bulk only
    fetched_at: date
    record_kind: RecordKind = "storefront"
    name: str
    alt_names: list[str] = []
    brand: str | None = None
    brand_wikidata: str | None = None
    branch: str | None = None
    source_categories: list[str] = []
    category_ids: list[str] = []  # canonical ids, broadest first
    address: Address
    lat: float | None = None
    lng: float | None = None
    geo_precision: GeoPrecision = "none"
    websites: list[ContactValue] = []
    phones: list[ContactValue] = []
    emails: list[ContactValue] = []
    socials: list[str] = []
    operating_status: OperatingStatus = "unknown"
    closed_on: date | None = None
    source_updated_on: date | None = None
    source_confidence: float | None = None
    legal: LegalEntity | None = None
    # The datasets an aggregator built this record from, so agreement with them is not counted twice.
    upstreams: list[str] = []
    # A source's own de-duplication unit and key inside it (AllThePlaces: the spider and its `ref`).
    source_dataset: str | None = None
    source_ref: str | None = None
    data_scope: DataScope


def require_shared(scope: str, writer: str) -> None:
    """Every shared writer (the lake, a shared cache) calls this before it stores anything."""
    if scope != "shared":
        raise OrgScopedData(f"{writer} stores shared data only; it was handed data_scope={scope!r}")
