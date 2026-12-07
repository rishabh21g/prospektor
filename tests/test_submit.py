"""Submitting a search and cancelling an org's searches, over a session that only records (no services).

The same code on Postgres, with its races, is in `tests/test_credits.py` and `tests/test_workers.py`.
"""

from types import SimpleNamespace
from typing import Any

import pytest

from prospektor.pipeline.models import Search
from prospektor.storage.protocol import PLAN, TaskKey
from prospektor.workers import submit
from prospektor.workers.submit import CancelRequest, OrgDeleted, Submission, cancel_org_searches, submit_search

pytestmark = pytest.mark.asyncio


class Answer:
    def __init__(self, rows: list[Any]):
        self._rows = rows

    def scalar(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalar_one(self) -> Any:
        return self._rows[0]

    def __iter__(self):
        return iter(self._rows)


class Session:
    """Keeps what it is given, in order: `("reserve",)`, a statement, `("add", row)`."""

    def __init__(self, *, org_live: bool = True, open_searches: tuple[str, ...] = ()):
        self.log: list[Any] = []
        self._answers = {
            submit._ORG_LIVE: [org_live],
            submit._OPEN_SEARCHES: [SimpleNamespace(id=search_id) for search_id in open_searches],
        }

    async def execute(self, statement: Any, parameters: Any = None) -> Answer:
        self.log.append(statement)
        return Answer(self._answers.get(statement, [None]))

    def add(self, row: Any) -> None:
        self.log.append(("add", row))

    async def flush(self) -> None:
        self.log.append(("flush",))


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Session:
    made = Session()
    stub(monkeypatch, made)
    return made


def stub(monkeypatch: pytest.MonkeyPatch, session: Session) -> None:
    async def reserve_search(db, org_id, search_id, *, scoring, verifying, limit, budget, finding=False):
        session.log.append(("reserve", org_id))
        return SimpleNamespace(limit=limit, amount=limit or 0, breakdown={})

    async def record_usage(db, org_id, counts):
        session.log.append(("usage", counts))

    async def insert_tasks(db, tasks):
        key = TaskKey(org_id="org_a", search_id=tasks[0].search_id, stage=PLAN, queue="search")
        return SimpleNamespace(queued=[key])

    async def ensure_lead_partitions(db, now=None):
        session.log.append(("partitions",))

    monkeypatch.setattr(submit.credits, "reserve_search", reserve_search)
    monkeypatch.setattr(submit.credits, "record_usage", record_usage)
    monkeypatch.setattr(submit, "insert_tasks", insert_tasks)
    monkeypatch.setattr(submit, "ensure_lead_partitions", ensure_lead_partitions)


def _added(session: Session) -> list[Any]:
    return [entry[1] for entry in session.log if isinstance(entry, tuple) and entry[0] == "add"]


async def test_the_creator_the_key_and_the_requests_own_fields_go_in_with_the_row(session: Session) -> None:
    by = Submission(user_id="usr_1", api_key_id=None, idempotency_key="once", extra={"name": "Leeds dentists"})
    plan = await submit_search(session, "org_a", Search(category="dentist", region="Leeds", limit=10), "dashboard", by=by)

    (row,) = _added(session)
    assert (row.id, row.org_id, row.origin) == (plan.search_id, "org_a", "dashboard")
    assert (row.created_by_user_id, row.api_key_id, row.idempotency_key) == ("usr_1", None, "once")
    assert row.params["name"] == "Leeds dentists" and row.params["region"] == "Leeds"
    # One insert: no statement updates the search afterwards.
    assert not [entry for entry in session.log if "UPDATE searches" in str(entry)]


async def test_a_search_submitted_outside_the_api_has_no_creator(session: Session) -> None:
    await submit_search(session, "org_a", Search(category="dentist", region="Leeds"))
    (row,) = _added(session)
    assert (row.created_by_user_id, row.api_key_id, row.idempotency_key, row.origin) == (None, None, None, "cli")


async def test_partitions_are_created_only_for_a_caller_that_asks(session: Session) -> None:
    await submit_search(session, "org_a", Search(category="dentist", region="Leeds"))
    assert ("partitions",) not in session.log

    session.log.clear()
    await submit_search(session, "org_a", Search(category="dentist", region="Leeds"), create_partitions=True)
    # Before the reservation: DDL never runs while the org's row is locked.
    assert session.log[:2] == [("partitions",), ("reserve", "org_a")]


async def test_a_submit_for_a_deleted_org_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    session = Session(org_live=False)
    stub(monkeypatch, session)
    with pytest.raises(OrgDeleted):
        await submit_search(session, "org_a", Search(category="dentist", region="Leeds"))

    assert _added(session) == []
    # The org is looked at under the lock the reservation took, not before it: that order closes the race.
    assert session.log == [("reserve", "org_a"), submit._ORG_LIVE]


async def test_deleting_an_org_cancels_each_open_search_without_keeping_results(monkeypatch: pytest.MonkeyPatch) -> None:
    session = Session(open_searches=("srch_1", "srch_2", "srch_3"))
    asked: list[tuple[str, str, bool]] = []

    async def request_cancel(db, org_id, search_id, *, keep_results=True):
        asked.append((org_id, search_id, keep_results))
        # `srch_2` ended between the read and its own row lock.
        return CancelRequest() if search_id == "srch_2" else CancelRequest(was="running", keep_results=keep_results)

    monkeypatch.setattr(submit, "request_cancel", request_cancel)
    cancelled = await cancel_org_searches(session, "org_a")

    assert asked == [("org_a", "srch_1", False), ("org_a", "srch_2", False), ("org_a", "srch_3", False)]
    assert [search_id for search_id, _ in cancelled] == ["srch_1", "srch_3"]
    assert all(request.notify and not request.keep_results for _, request in cancelled)
    assert "org_id = :org_id" in str(submit._OPEN_SEARCHES)
