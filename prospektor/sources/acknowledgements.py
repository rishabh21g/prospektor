"""The statements an organisation owner must accept before a source may run.

A text is never edited in place: a changed text is a new version, and every org must accept it again.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Acknowledgement:
    version: str
    paragraphs: tuple[str, ...]
    statement: str  # what the owner ticks
    reviewed: bool  # False until a lawyer has read it. A record, not a gate

    @property
    def text(self) -> str:
        """The statement to show: the paragraphs, then the sentence the owner accepts, as the last one."""
        return "\n\n".join((*self.paragraphs, self.statement))


# Drafted by engineers. NOT reviewed by a lawyer; shown to customers all the same.
GOOGLE_PLACES = Acknowledgement(
    version="google-places-2026-10",
    paragraphs=(
        "You are connecting your own Google Maps Platform API key.",
        "Google's Maps Platform Terms say that a customer will not \"pre-fetch, index, store, reshare, or rehost "
        'Google Maps Content outside the services" and will not "copy and save business names, addresses, or user '
        'reviews" (§3.2.3(a)), and will not cache Google Maps Content except as Google\'s service terms allow '
        "(§3.2.3(b)).",
        "Prospektor will store the business names, addresses, phone numbers, websites and coordinates returned for "
        "your searches, and will let you export them. That is not permitted by those terms. The agreement with "
        "Google is yours, so the breach is yours, and Google may act against your Google Cloud account and key "
        "under its terms. Google bills you directly for the requests Prospektor makes with your key.",
        "Prospektor labels everything that came from Google, keeps it only in your organisation, and lets you "
        "delete all of it at any time.",
        "This is not legal advice. If you are unsure, do not enable this source.",
    ),
    statement=(
        "I have authority to accept this for my organisation, I have read Google's terms, and I accept this risk."
    ),
    reviewed=False,
)

_BY_VERSION = {text.version: text for text in (GOOGLE_PLACES,)}


def text_of(version: str | None) -> Acknowledgement | None:
    """The text a connector's `spec.acknowledgement` names; None when it names none."""
    return _BY_VERSION.get(version) if version else None
