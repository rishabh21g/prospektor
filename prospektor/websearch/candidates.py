"""Which search results could be a business's own website at all. Pure."""

from collections.abc import Iterable

import httpx

from prospektor.core.normalize import domain_of
from prospektor.websearch.provider import Candidate

MAX_CANDIDATES = 8
TITLE_CHARS = 150
SNIPPET_CHARS = 300

# First labels of registered domains that list, review, map, sell for or write about businesses.
# Compared as a label, so every country's domain of a brand falls with it. Shared hosts (social
# networks, site builders) are `core.normalize.SHARED_HOSTS`, which `domain_of` already refuses.
NOT_A_BUSINESS_SITE = frozenset({
    # directories and people search
    "yelp", "yellowpages", "whitepages", "yell", "truelocal", "hotfrog", "cylex", "manta", "bbb", "foursquare",
    "mapquest", "chamberofcommerce", "superpages", "citysearch", "localsearch", "pagesjaunes", "gelbeseiten",
    "dasoertliche", "gulesider", "paginegialle", "paginasamarillas", "justdial", "sulekha", "indiamart", "192",
    "thomsonlocal", "scoot", "brownbook", "tupalo", "infobel", "europages", "kompass", "nextdoor", "alignable",
    "startlocal", "localista", "wordofmouth", "oneflare", "hipages", "yellow", "finda", "neighbourly", "birdeye",
    # reviews, trades and health directories
    "tripadvisor", "trustpilot", "productreview", "glassdoor", "angi", "angieslist", "homeadvisor", "thumbtack",
    "houzz", "checkatrade", "trustatrader", "mybuilder", "bark", "healthgrades", "zocdoc", "vitals", "webmd",
    "doctolib", "whatclinic", "healthengine", "hotdoc", "ratemds", "avvo", "justia", "findlaw", "lawyers",
    # maps and search engines
    "google", "bing", "apple", "waze", "here", "openstreetmap", "duckduckgo", "yahoo", "brave",
    # booking, delivery and marketplaces
    "booking", "expedia", "hotels", "agoda", "airbnb", "opentable", "resy", "thefork", "quandoo", "ubereats",
    "doordash", "grubhub", "deliveroo", "justeat", "menulog", "zomato", "fresha", "treatwell", "booksy",
    "vagaro", "mindbodyonline", "amazon", "ebay", "etsy", "gumtree", "craigslist", "groupon",
    # company data, registers and jobs
    "opencorporates", "dnb", "zoominfo", "crunchbase", "rocketreach", "apollo", "bloomberg", "endole",
    "companycheck", "bizapedia", "abr", "service", "indeed", "seek", "ziprecruiter",
    # encyclopedias, forums and publishing
    "wikipedia", "wikidata", "reddit", "quora", "pinterest", "medium", "blogspot", "tumblr", "github", "whatsapp",
    "t", "wa", "threads", "snapchat", "vimeo",
})  # fmt: skip


def business_sites(found: Iterable[Candidate], limit: int = MAX_CANDIDATES) -> list[Candidate]:
    """The results that are not a directory, a social network, an aggregator or a marketplace: one
    per registered domain, in the provider's order, each as the home URL the crawl would start from."""
    kept: list[Candidate] = []
    seen: set[str] = set()
    for result in found:
        try:
            url = httpx.URL(result.url.strip())
        except (httpx.InvalidURL, ValueError):
            continue
        if url.scheme not in ("http", "https") or not url.host or url.userinfo:
            continue
        # None for a shared host and for anything with no registered domain, such as an IP address.
        domain = domain_of(f"{url.scheme}://{url.host}/")
        if not domain or domain in seen or domain.split(".")[0] in NOT_A_BUSINESS_SITE:
            continue
        seen.add(domain)
        kept.append(
            Candidate(
                url=f"{url.scheme}://{url.host.lower()}/",
                title=result.title[:TITLE_CHARS],
                snippet=result.snippet[:SNIPPET_CHARS],
            )
        )
        if len(kept) == limit:
            break
    return kept
