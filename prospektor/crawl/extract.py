"""Pull emails, phones and contact-page links out of one HTML page: from the text, from
`mailto:` and `tel:` links, and from JSON-LD.
"""

import json
import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urldefrag, urljoin

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from prospektor.core.emails import EMAIL_RE, clean_email
from prospektor.core.models import Found
from prospektor.core.normalize import domain_of

_CONTACT_RE = re.compile(r"contact|kontakt|contato|contacto|get-in-touch|impressum", re.I)
# Not "locations": on a chain site those links lead to other branches.
_ABOUT_RE = re.compile(r"about|team|ueber-uns|sobre", re.I)
_CFEMAIL_HREF = "/cdn-cgi/l/email-protection#"
_MAX_CONTACT_LINKS = 2
# Menus, footers and forms repeat on every page and say little about the business.
_BOILERPLATE_TAGS = ["nav", "footer", "form", "iframe", "select", "button"]
PAGE_TEXT_CHARS = 4000


@dataclass
class PageContacts:
    emails: list[Found] = field(default_factory=list)
    phones: list[Found] = field(default_factory=list)
    contact_links: list[str] = field(default_factory=list)
    text: str = ""  # visible text, boilerplate stripped, capped at PAGE_TEXT_CHARS


def decode_cfemail(encoded: str) -> str:
    """Undo Cloudflare's email obfuscation: first byte is an XOR key for the rest."""
    try:
        data = bytes.fromhex(encoded)
    except ValueError:
        return ""
    return "".join(chr(byte ^ data[0]) for byte in data[1:])


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _walk(node):
    """Every dict inside a JSON-LD blob, including @graph and nested entities."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _jsonld_nodes(tree: HTMLParser):
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text() or "")
        except ValueError:
            continue
        yield from _walk(data)


def _scheme_target(href: str, scheme: str) -> str:
    return unquote(href[len(scheme) :].split("?")[0]).strip()


def _contact_links(tree: HTMLParser, page_url: str) -> list[str]:
    site = domain_of(page_url)
    here = urldefrag(page_url)[0].rstrip("/")
    ranked = []
    for anchor in tree.css("a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = urldefrag(urljoin(page_url, href))[0]
        if not url.startswith("http") or domain_of(url) != site or url.rstrip("/") == here:
            continue
        label = f"{url} {anchor.text() or ''}"
        if _CONTACT_RE.search(label):
            ranked.append((0, url))
        elif _ABOUT_RE.search(label):
            ranked.append((1, url))
    ranked.sort(key=lambda item: item[0])
    return list(dict.fromkeys(url for _, url in ranked))[:_MAX_CONTACT_LINKS]


def _visible_text(tree: HTMLParser, limit: int = PAGE_TEXT_CHARS) -> str:
    """Title, meta description and body text. Expects scripts and styles to be stripped already."""
    title = tree.css_first("title")
    meta = tree.css_first('meta[name="description"]')
    tree.strip_tags(_BOILERPLATE_TAGS)
    parts = [
        title.text() if title else "",
        (meta.attributes.get("content") or "") if meta else "",
        tree.body.text(separator=" ") if tree.body else "",
    ]
    return " ".join(" ".join(parts).split())[:limit]


def page_text(html: str, limit: int = PAGE_TEXT_CHARS) -> str:
    """One page's visible text, as `extract_contacts` reads it, capped at `limit` characters."""
    tree = HTMLParser(html)
    tree.strip_tags(["script", "style", "noscript", "svg", "template"])
    return _visible_text(tree, limit)


def extract_contacts(html: str, page_url: str) -> PageContacts:
    tree = HTMLParser(html)
    emails: dict[str, Found] = {}
    phones: dict[str, Found] = {}

    def add_email(candidate: str, method: str, **near) -> None:
        email = clean_email(candidate.removeprefix("mailto:"))
        if email and email not in emails:
            emails[email] = Found(value=email, page=page_url, method=method, **near)

    def add_phone(candidate: str, method: str, **near) -> None:
        phone = candidate.strip()
        if phone and phone not in phones:
            phones[phone] = Found(value=phone, page=page_url, method=method, **near)

    # JSON-LD first: it is the only source that ties a contact to a branch.
    for node in _jsonld_nodes(tree):
        node_emails = [e for e in _as_list(node.get("email")) if isinstance(e, str)]
        node_phones = [p for p in _as_list(node.get("telephone")) if isinstance(p, str)]
        if not node_emails and not node_phones:
            continue
        address = node.get("address")
        postcode = str(address.get("postalCode") or "") or None if isinstance(address, dict) else None
        for email in node_emails:
            add_email(email, "jsonld", near_phones=node_phones, near_postcode=postcode)
        for phone in node_phones:
            add_phone(phone, "jsonld", near_postcode=postcode)

    for anchor in tree.css("a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        lowered = href.lower()
        if lowered.startswith("mailto:"):
            for address in _scheme_target(href, "mailto:").split(","):
                add_email(address, "mailto")
        elif lowered.startswith("tel:"):
            add_phone(_scheme_target(href, "tel:"), "tel")
        elif _CFEMAIL_HREF in href:
            add_email(decode_cfemail(href.split(_CFEMAIL_HREF, 1)[1]), "cfemail")
    for node in tree.css("[data-cfemail]"):
        add_email(decode_cfemail(node.attributes.get("data-cfemail") or ""), "cfemail")

    links = _contact_links(tree, page_url)

    tree.strip_tags(["script", "style", "noscript", "svg", "template"])
    text = tree.body.text(separator=" ") if tree.body else ""
    for match in EMAIL_RE.finditer(text):
        add_email(match.group(0), "text")

    return PageContacts(
        emails=list(emails.values()),
        phones=list(phones.values()),
        contact_links=links,
        text=_visible_text(tree),
    )
