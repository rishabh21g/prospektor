"""Which leads a request means: the `selection` of the lists and exports endpoints as one SQL condition on `leads`.

A selection is `{ids}`, `{filter, exclude_ids?}`, `{search_id}` or `{list_id}`. The filter is the leads
endpoints' own (`lead_reads.LeadFilter` and `conditions`). "Everything matching a filter" stays a
filter all the way to the statement: it is never expanded into ids in Python.
"""

from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import ColumnElement, exists, select

from prospektor.storage.lead_reads import CONTACTS, LEADS, LIST_LEADS, SOURCES, LeadFilter, conditions

__all__ = ["CONTACTS", "LEADS", "LIST_LEADS", "SOURCES", "LeadFilter", "Selection", "matching_ids", "selection_conditions"]


class Selection(BaseModel):
    """Exactly one of the four ways to name leads. `exclude_ids` goes with `filter` only."""

    model_config = ConfigDict(extra="forbid")

    ids: list[str] | None = Field(default=None, min_length=1)
    filter: LeadFilter | None = None
    exclude_ids: list[str] | None = None
    search_id: str | None = None
    list_id: str | None = None

    @model_validator(mode="after")
    def _one_way(self) -> Self:
        named = [name for name in ("ids", "filter", "search_id", "list_id") if getattr(self, name) is not None]
        if len(named) != 1:
            raise ValueError("give exactly one of ids, filter, search_id or list_id")
        if self.exclude_ids is not None and self.filter is None:
            raise ValueError("exclude_ids goes with filter")
        return self

    @property
    def one_search(self) -> str | None:
        """The search every selected lead belongs to, when the selection names one."""
        return self.search_id or (self.filter.search_id if self.filter else None)

    def stored(self) -> dict[str, Any]:
        """The JSON kept in `exports.selection`: what was sent, and nothing that was not."""
        return self.model_dump(mode="json", exclude_none=True)


def selection_conditions(org_id: str, selection: Selection) -> list[ColumnElement[bool]]:
    """Conditions on `leads` for the org's leads in the selection."""
    own = LEADS.c.org_id == org_id
    if selection.ids is not None:
        return [own, LEADS.c.id.in_(selection.ids)]
    if selection.search_id is not None:
        return [own, LEADS.c.search_id == selection.search_id]
    if selection.list_id is not None:
        in_list = exists().where(
            LIST_LEADS.c.lead_id == LEADS.c.id, LIST_LEADS.c.list_id == selection.list_id, LIST_LEADS.c.org_id == org_id
        )
        return [own, in_list]
    found = conditions(org_id, selection.filter or LeadFilter())
    if selection.exclude_ids:
        found.append(LEADS.c.id.not_in(selection.exclude_ids))
    return found


def matching_ids(org_id: str, selection: Selection) -> Any:
    """`SELECT id FROM leads` over the selection: the source of set-based writes."""
    return select(LEADS.c.id).where(*selection_conditions(org_id, selection))
