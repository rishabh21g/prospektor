"""What resolution produces: one business with the records and values it was built from."""

from typing import Literal

from pydantic import BaseModel

from prospektor.sources.record import ContactValue, LegalEntity


class Member(BaseModel):
    """One record of the cluster: a `lead_sources` row."""

    source: str
    source_record_id: str
    release: str | None
    key_scope: Literal["platform", "customer"]
    # How the record joined: the strongest rule linking it to another member; None for a record on its own.
    match_rule: str | None
    match_score: float | None
    via_source: str | None = None  # set when a record joined only through an org-scoped value


class Contact(ContactValue):
    """A value with its field: a `lead_contacts` row, one per (value, source)."""

    field: Literal["website", "phone", "email"]


class PrimaryFields(BaseModel):
    name: str
    address: str | None
    locality: str | None
    postcode: str | None
    region: str | None
    country: str
    lat: float | None
    lng: float | None
    website: str | None
    category: str | None
    categories: list[str]
    operating_status: str


class ResolvedLead(BaseModel):
    place_key: str  # stable across searches
    # The record the key is made from: (source, source_record_id).
    anchor: tuple[str, str]
    members: list[Member]
    contacts: list[Contact]
    socials: list[str]
    primary: PrimaryFields
    confidence: float
    chain_key: str | None = None
    legal: LegalEntity | None = None
