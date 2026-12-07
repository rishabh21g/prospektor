"""What two records are compared on: phones, domain, name key, address key."""

import re
from dataclasses import dataclass
from functools import lru_cache

from prospektor.core.normalize import domain_of
from prospektor.resolution.config import PRECEDENCE, UPSTREAM_SOURCE, rank
from prospektor.sources.record import PlaceRecord
from prospektor.taxonomy.tree import load

_LEGAL_FORMS = {"ltd", "limited", "pty", "llc", "inc", "gmbh", "as", "sarl", "sas"}
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_UNPINNED = {"postcode", "locality", "none"}


def name_key(name: str) -> str:
    """Lowercased, punctuation removed, legal-form words removed."""
    words = _WORD_RE.findall(name.lower())
    return " ".join(word for word in words if word not in _LEGAL_FORMS) or " ".join(words)


@lru_cache
def _generic_names() -> frozenset[str]:
    names = set()
    for category in load().all():
        names.update({name_key(category.label), name_key(category.id.replace("_", " "))})
        names.update(name_key(word) for word in category.synonyms)
    return frozenset(names)


def is_generic(key: str) -> bool:
    """A name that is only a category word ("Dentist", "Plumbers") identifies no particular business."""
    return key in _generic_names() or key.removesuffix("s") in _generic_names()


def addr_key(record: PlaceRecord) -> str | None:
    """Postcode + house number + first street word, when the source gives them apart."""
    address = record.address
    if not (address.postcode and address.house_number and address.street):
        return None
    street = _WORD_RE.findall(address.street.lower())
    if not street:
        return None
    return f"{address.postcode.replace(' ', '').lower()}|{address.house_number.lower()}|{street[0]}"


@dataclass(frozen=True)
class Entry:
    """A record with everything matching needs, computed once."""

    record: PlaceRecord
    is_candidate: bool
    phones: frozenset[str]
    domain: str | None
    name_key: str
    lowered: str
    addr_key: str | None
    pinned: bool  # coordinates good enough for a distance rule
    origin: str  # the source this record is independent evidence from

    @property
    def key(self) -> tuple[str, str]:
        return self.record.source, self.record.source_record_id

    @property
    def order(self) -> tuple[int, str]:
        return rank(self.record.source, PRECEDENCE), self.record.source_record_id


def origin_of(record: PlaceRecord) -> str:
    """An Overture row built from Foursquare or AllThePlaces is that source's evidence, not a second opinion."""
    if record.upstreams:
        return UPSTREAM_SOURCE.get(record.upstreams[0].lower(), record.source)
    return record.source


def entry(record: PlaceRecord, is_candidate: bool) -> Entry:
    located = record.lat is not None and record.lng is not None
    return Entry(
        record=record,
        is_candidate=is_candidate,
        phones=frozenset(phone.value for phone in record.phones),
        domain=next((d for d in (domain_of(site.value) for site in record.websites) if d), None),
        name_key=name_key(record.name),
        lowered=record.name.lower(),
        addr_key=addr_key(record),
        pinned=located and record.geo_precision not in _UNPINNED,
        origin=origin_of(record),
    )
