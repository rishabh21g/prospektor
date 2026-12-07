"""Thresholds and source orders. Every number is an ESTIMATE until a labelled set exists."""

import os
from dataclasses import dataclass, fields


@dataclass(frozen=True)
class Thresholds:
    near_km: float = 0.25
    far_km: float = 2.0
    name_similarity: float = 90
    address_name_similarity: float = 80
    max_cluster_span_km: float = 0.5
    # A phone, domain or address shared by more records than this says nothing; it is not used for blocking.
    max_block: int = 200
    # A domain on this many candidates with unlike names is a directory or a platform, not their own site.
    shared_host_min_leads: int = 5
    shared_host_name_similarity: float = 50

    @classmethod
    def from_env(cls) -> "Thresholds":
        """Defaults, each overridable by PROSPEKTOR_ER_<NAME>."""
        given = {
            field.name: field.type(os.environ[f"PROSPEKTOR_ER_{field.name.upper()}"])
            for field in fields(cls)
            if f"PROSPEKTOR_ER_{field.name.upper()}" in os.environ
        }
        return cls(**given)


# Whose value is most likely current and specific to the location, best first.
PRECEDENCE = (
    "site_crawl", "alltheplaces", "google_places", "brreg", "foursquare_api", "foursquare_os", "overture",
    "apollo", "prospeo", "sirene", "companies_house",
)  # fmt: skip

# Whose record id names the business across searches, first choice first. Overture leads because
# every lead made before a second source existed is keyed by its Overture record.
IDENTITY = ("overture", "foursquare_os", "alltheplaces", "brreg", "sirene", "companies_house")

# Confidence for a source that publishes no score of its own.
PRIOR = {"alltheplaces": 0.9, "google_places": 0.9, "foursquare_os": 0.7, "foursquare_api": 0.8}
DEFAULT_PRIOR = 0.5
CORROBORATION = 0.1

# Overture names the dataset a record came from; these are sources we also hold directly.
UPSTREAM_SOURCE = {"foursquare": "foursquare_os", "alltheplaces": "alltheplaces"}


def rank(source: str, order: tuple[str, ...] = PRECEDENCE) -> int:
    return order.index(source) if source in order else len(order)
