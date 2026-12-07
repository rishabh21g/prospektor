import asyncio

from prospektor.core.models import Found, SiteResult
from prospektor.crawl.extract import extract_contacts
from prospektor.crawl.fetch import Fetcher
from prospektor.crawl.robots import Robots

SITE_TEXT_CHARS = 4000


def _site_text(pages: list[str]) -> str:
    """One excerpt for the site: every fetched page gets an equal share of the budget."""
    pages = [text for text in pages if text]
    if not pages:
        return ""
    share = SITE_TEXT_CHARS // len(pages)
    return "\n\n".join(text[:share] for text in pages)


async def crawl_site(url: str, fetcher: Fetcher, robots: Robots, delay: float = 1.0) -> SiteResult:
    """Fetch a business's page plus its contact/about pages and collect what they publish."""
    permission = await robots.status(url)
    if permission != "allowed":
        return SiteResult(url=url, status="robots" if permission == "disallowed" else "error")
    home = await fetcher.get(url)
    if home is None:
        return SiteResult(url=url, status="error")
    if home.blocked:
        return SiteResult(url=url, status="blocked")
    if not home.ok:
        return SiteResult(url=url, status="error")

    emails: dict[str, Found] = {}
    phones: dict[str, Found] = {}
    contacts = extract_contacts(home.html, home.final_url)
    pages = 1
    texts = [contacts.text]

    def collect(found) -> None:
        for email in found.emails:
            emails.setdefault(email.value, email)
        for phone in found.phones:
            phones.setdefault(phone.value, phone)

    collect(contacts)
    for link in contacts.contact_links:
        if not await robots.allowed(link):
            continue
        await asyncio.sleep(delay)
        page = await fetcher.get(link)
        if page is not None and page.ok:
            found = extract_contacts(page.html, page.final_url)
            collect(found)
            texts.append(found.text)
            pages += 1

    return SiteResult(
        url=url,
        status="ok",
        emails=list(emails.values()),
        phones=list(phones.values()),
        pages=pages,
        text=_site_text(texts),
    )
