"""Who runs a domain's mail, read from its public DNS: the mailbox provider, SPF, the DMARC policy and
the sending platform named in SPF.

`classify` is pure. `lookup` asks DNS; an answer that did not arrive is "unknown" (None), never "absent".
"""

import asyncio

import dns.asyncresolver
import dns.exception
import dns.resolver

from prospektor.core.models import MailProfile
from prospektor.core.normalize import domain_of

LIFETIME_S = 5.0
# The name has no such record. Servers that failed or timed out are not this: they are "unknown".
_ABSENT = (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer)
ATTEMPTS = 2
_DMARC_POLICIES = ("none", "quarantine", "reject")

# Part of an MX host -> (provider, the name shown).
_MX_PROVIDERS: tuple[tuple[str, str, str], ...] = (
    ("aspmx.l.google.com", "google", "Google Workspace"),
    ("googlemail.com", "google", "Google Workspace"),
    ("google.com", "google", "Google Workspace"),
    ("mail.protection.outlook.com", "microsoft", "Microsoft 365"),
    ("outlook.com", "microsoft", "Microsoft 365"),
    ("pphosted.com", "other", "Proofpoint"),
    ("mimecast.com", "other", "Mimecast"),
    ("messagelabs.com", "other", "Symantec"),
    ("zoho.com", "other", "Zoho Mail"),
    ("zoho.eu", "other", "Zoho Mail"),
    ("secureserver.net", "other", "GoDaddy"),
    ("mailgun.org", "other", "Mailgun"),
    ("amazonaws.com", "other", "Amazon SES"),
    ("improvmx.com", "other", "ImprovMX"),
    ("forwardemail.net", "other", "Forward Email"),
)

# Part of an SPF record -> the platform it sends through. Dedicated senders come before the mailbox
# providers' own includes, so a domain on Google that mails through SendGrid reports SendGrid.
_SENDERS: tuple[tuple[str, str], ...] = (
    ("sendgrid.net", "SendGrid"),
    ("mailgun.org", "Mailgun"),
    ("amazonses.com", "Amazon SES"),
    ("mandrillapp.com", "Mailchimp"),
    ("mcsv.net", "Mailchimp"),
    ("mailchimp.com", "Mailchimp"),
    ("sparkpostmail.com", "SparkPost"),
    ("postmarkapp.com", "Postmark"),
    ("mailersend.net", "MailerSend"),
    ("mktomail.com", "Marketo"),
    ("hubspotemail.net", "HubSpot"),
    ("customeriomail.com", "Customer.io"),
    ("pphosted.com", "Proofpoint"),
    ("zoho.com", "Zoho"),
    ("_spf.google.com", "Google Workspace"),
    ("spf.protection.outlook.com", "Microsoft 365"),
)


def _provider(mx_hosts: list[str]) -> tuple[str, str | None]:
    if not mx_hosts:
        return "none", None
    for host in mx_hosts:
        for part, provider, name in _MX_PROVIDERS:
            if part in host:
                return provider, name
    # An MX we do not know is named by its operator's domain, which reads better than a raw host.
    return "other", domain_of(mx_hosts[0]) or mx_hosts[0]


def _dmarc_policy(record: str) -> str | None:
    """The `p=` of a DMARC record; None when there is no valid record."""
    low = record.lower()
    if "v=dmarc1" not in low:
        return None
    for part in low.split(";"):
        key, _, value = part.strip().partition("=")
        if key.strip() == "p" and value.strip() in _DMARC_POLICIES:
            return value.strip()
    return None


def classify(mx_hosts: list[str], txt_records: list[str], dmarc_records: list[str]) -> MailProfile:
    hosts = [host.lower().rstrip(".") for host in mx_hosts]
    provider, name = _provider(hosts)
    spf = next((record for record in txt_records if record.lower().startswith("v=spf1")), None)
    sender = next((label for part, label in _SENDERS if spf and part in spf.lower()), None)
    policy = next((found for record in dmarc_records if (found := _dmarc_policy(record))), None)
    return MailProfile(provider=provider, provider_name=name, spf=spf is not None, dmarc=policy, sender=sender)


async def _ask(name: str, kind: str, tcp: bool = False) -> list[str] | None:
    try:
        answer = await dns.asyncresolver.resolve(name, kind, lifetime=LIFETIME_S, tcp=tcp)
    except dns.resolver.NoAnswer:
        # Some resolvers answer a TXT set too large for UDP with nothing at all, and no truncation
        # flag. An empty TXT answer is believed only once it has also come back empty over TCP.
        return await _ask(name, kind, tcp=True) if kind == "TXT" and not tcp else []
    except _ABSENT:
        return []
    except dns.exception.DNSException:
        return None
    if kind == "MX":
        return [str(record.exchange) for record in sorted(answer, key=lambda record: record.preference)]
    return [b"".join(record.strings).decode("utf-8", "replace") for record in answer]


async def _records(name: str, kind: str) -> list[str] | None:
    """The records' text; [] when the name has none; None when DNS did not answer, asked twice."""
    for _ in range(ATTEMPTS):
        found = await _ask(name, kind)
        if found is not None:
            return found
    return None


async def lookup(domain: str) -> MailProfile | None:
    """The domain's mail profile, from three DNS questions asked at once. None when any went unanswered."""
    mx, txt, dmarc = await asyncio.gather(
        _records(domain, "MX"), _records(domain, "TXT"), _records(f"_dmarc.{domain}", "TXT")
    )
    if mx is None or txt is None or dmarc is None:
        return None
    return classify(mx, txt, dmarc)
