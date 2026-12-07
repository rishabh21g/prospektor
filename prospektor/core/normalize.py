import phonenumbers
import tldextract

# Bundled public-suffix snapshot only: no network call, no cache file.
_extract = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)

# Hosts where many unrelated businesses share one registered domain, so the
# domain says nothing about whether two records are the same business.
SHARED_HOSTS = {
    "facebook.com",
    "instagram.com",
    "linkedin.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "tiktok.com",
    "google.com",
    "business.site",
    "linktr.ee",
    "wixsite.com",
    "wordpress.com",
    "squarespace.com",
    "weebly.com",
    "godaddysites.com",
    "yelp.com",
    "yellowpages.com.au",
    "healthengine.com.au",
    "hotdoc.com.au",
}


def clean_url(url: str | None) -> str | None:
    if not url or not url.strip():
        return None
    url = url.strip()
    if "://" not in url:
        url = "http://" + url
    return url


def domain_of(url: str | None) -> str | None:
    """Registered domain of a URL, or None if missing or a shared host."""
    url = clean_url(url)
    if not url:
        return None
    domain = _extract(url).top_domain_under_public_suffix.lower()
    if not domain or domain in SHARED_HOSTS:
        return None
    return domain


def e164(raw: str | None, country: str | None) -> str | None:
    """Phone number in E.164, or None if it is not valid for the country."""
    if not raw:
        return None
    try:
        number = phonenumbers.parse(raw, country)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_valid_number(number):
        return None
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def unique(items) -> list:
    return list(dict.fromkeys(i for i in items if i))
