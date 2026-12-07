"""The stage graph: every transition, as pure functions."""

from prospektor.pipeline.models import Search
from prospektor.storage.protocol import TaskKey, TaskState
from prospektor.workers import graph
from prospektor.workers.graph import LeadFacts

SEARCH = Search(id="srch_1", category="dentist", region="Leeds")
SCORED = SEARCH.model_copy(update={"icp": "family dentists"})


def shape(tasks) -> list[tuple[str, str]]:
    return [(task.lead_id, task.stage) for task in tasks]


def key(stage: str, lead_id: str = "lead_1") -> TaskKey:
    return TaskKey(search_id="srch_1", lead_id=lead_id, stage=stage, org_id="org_1", queue="search")


def site(lead_id: str, url: str, **facts) -> LeadFacts:
    domain = url.split("/")[2]
    return LeadFacts(lead_id=lead_id, website=url, domain=domain, **facts)


def test_plan_is_followed_by_resolve_born_queued():
    [resolve] = graph.after_plan("srch_1")
    assert (resolve.stage, resolve.lead_id) == ("resolve", "")
    assert resolve.row()["state"] == TaskState.QUEUED and resolve.row()["queue"] == "search"


def test_a_lead_with_an_uncached_site_is_crawled_and_one_with_a_cached_site_is_merged():
    tasks = graph.after_resolve(SEARCH, [site("a", "http://a.com/"), site("b", "http://b.com/", cached=True)])
    assert shape(tasks) == [("a", "crawl"), ("b", "merge")]
    crawl, merge = tasks
    assert crawl.input == {"url": "http://a.com/", "domain": "a.com", "need_text": False}
    assert crawl.row()["state"] == merge.row()["state"] == TaskState.PENDING
    assert (crawl.row()["queue"], merge.row()["queue"]) == ("crawl", "search")
    assert merge.input == {"crawl_failed": False}


def test_scoring_asks_the_crawl_for_the_site_text():
    [crawl] = graph.after_resolve(SCORED, [site("a", "http://a.com/")])
    assert crawl.input["need_text"] is True


def test_a_lead_without_a_crawlable_site_goes_to_enrich_score_or_nowhere():
    no_site = [LeadFacts(lead_id="mail", has_emails=True), LeadFacts(lead_id="bare")]
    assert shape(graph.after_resolve(SEARCH, no_site)) == [("mail", "enrich")]
    assert shape(graph.after_resolve(SCORED, no_site)) == [("mail", "enrich"), ("bare", "score")]


def test_without_the_crawl_only_verification_gives_a_lead_work():
    leads = [site("a", "http://a.com/", has_emails=True), LeadFacts(lead_id="bare")]
    assert graph.after_resolve(SEARCH.model_copy(update={"crawl": False}), leads) == []
    verifying = SEARCH.model_copy(update={"crawl": False, "verify": True})
    assert shape(graph.after_resolve(verifying, leads)) == [("a", "enrich")]
    only_verified = SEARCH.model_copy(update={"crawl": False, "only_verified": True})
    assert shape(graph.after_resolve(only_verified, leads)) == [("a", "enrich")]


def test_a_url_shared_by_several_leads_is_crawled_once():
    leads = [site("a", "http://chain.com/"), site("b", "http://chain.com/"), site("c", "http://other.com/")]
    assert shape(graph.after_resolve(SEARCH, leads)) == [("a", "crawl"), ("c", "crawl")]
    # Cached: nothing to wait for, so every lead on the URL merges at once.
    cached = [lead.model_copy(update={"cached": True}) for lead in leads[:2]]
    assert shape(graph.after_resolve(SEARCH, cached)) == [("a", "merge"), ("b", "merge")]


def test_release_order_puts_every_domains_first_url_before_any_domains_second():
    leads = [
        site("a1", "http://a.com/one"),
        site("a2", "http://a.com/two"),
        site("b1", "http://b.com/"),
        site("a3", "http://a.com/three"),
    ]
    tasks = graph.after_resolve(SEARCH, leads)
    released = [task.lead_id for task in sorted(tasks, key=lambda task: task.release_order)]
    assert released == ["a1", "b1", "a2", "a3"]


def test_a_crawl_is_followed_by_its_merge_which_is_told_of_a_failure():
    [merge] = graph.after_crawl("srch_1", "a", crawl_failed=True)
    assert (merge.lead_id, merge.stage, merge.input) == ("a", "merge", {"crawl_failed": True})
    assert graph.after_crawl("srch_1", "a", crawl_failed=False)[0].input == {"crawl_failed": False}


def test_merge_is_followed_by_enrich_when_the_lead_has_emails_else_by_score():
    assert shape(graph.after_merge(SEARCH, "a", has_emails=True)) == [("a", "enrich")]
    assert graph.after_merge(SEARCH, "a", has_emails=False) == []
    assert shape(graph.after_merge(SCORED, "a", has_emails=True)) == [("a", "enrich")]
    assert shape(graph.after_merge(SCORED, "a", has_emails=False)) == [("a", "score")]


def test_merge_creates_the_merges_of_the_leads_that_share_its_site():
    tasks = graph.after_merge(SEARCH, "a", has_emails=True, crawl_failed=True, followers=["b", "c"])
    assert shape(tasks) == [("a", "enrich"), ("b", "merge"), ("c", "merge")]
    assert all(task.input == {"crawl_failed": True} for task in tasks[1:])


def test_enrich_is_followed_by_score_only_when_an_icp_was_given():
    assert graph.after_enrich(SEARCH, "a") == []
    assert shape(graph.after_enrich(SCORED, "a")) == [("a", "score")]


def test_score_is_followed_by_opener_at_or_above_the_threshold():
    search = SCORED.model_copy(update={"score_threshold": 60})
    assert shape(graph.after_score(search, "a", icp_score=60)) == [("a", "opener")]
    assert graph.after_score(search, "a", icp_score=59) == []
    assert graph.after_score(search, "a", icp_score=None) == []
    assert graph.after_score(search, "a", icp_score=90)[0].row()["queue"] == "enrich"


def test_a_task_that_failed_for_good_still_moves_its_lead_on():
    [merge] = graph.failure_successors(key("crawl"))
    assert (merge.lead_id, merge.stage, merge.input) == ("lead_1", "merge", {"crawl_failed": True})
    assert shape(graph.failure_successors(key("merge"))) == [("lead_1", "enrich")]
    assert shape(graph.failure_successors(key("enrich"))) == [("lead_1", "score")]
    for last in ("score", "opener"):
        assert graph.failure_successors(key(last)) == []


def test_a_failed_plan_or_resolve_ends_the_search_through_finalize():
    for stage in ("plan", "resolve"):
        [finalize] = graph.failure_successors(key(stage, lead_id=""))
        assert (finalize.stage, finalize.lead_id) == ("finalize", "")
    assert graph.failure_successors(key("finalize", lead_id="")) == []
