"""The `apollo` source connector against `apollo_fakes.FakeApollo`.

Nothing here, and nothing in the connector, has met Apollo: the shapes are the reference pages'.
"""

import asyncio

import httpx
import pytest
from apollo_fakes import DOMAIN, TOKEN, FakeApollo, context, organization, person

from prospektor.sources.base import PlaceQuery
from prospektor.sources.enrichment import LeadView, named
from prospektor.sources.errors import OrgScopedData, SourceBudgetExceeded, SourceError, SourceRejected
from prospektor.sources.live.apollo import MATCH, ORGANIZATION, PEOPLE, PROFILE, ApolloConnector, credential_of
from prospektor.sources.record import require_shared
from prospektor.sources.registry import DISABLED_ENV, catalogue
from prospektor.sources.spec import ORG_SCOPED_SOURCES, Capability, spec_problems

LEAD = LeadView(name="Smile Dental", domain=DOMAIN, website=f"http://{DOMAIN}/", country="AU")
WITH_PEOPLE = LEAD.model_copy(update={"people": True})


def ask(apollo, lead=LEAD, **ctx):
    return asyncio.run(ApolloConnector().enrich(lead, context(apollo, **ctx)))


def test_the_declaration_is_sound_org_scoped_and_never_on_by_default():
    spec = ApolloConnector.spec
    assert spec_problems(spec) == [] and spec.name in ORG_SCOPED_SOURCES
    assert spec.capabilities == {Capability.ENRICH_PLACE}
    assert (spec.credential.scope, spec.data_scope, spec.cost.billed_to) == ("org", "org", "org")
    assert (spec.default_enabled, spec.acknowledgement, spec.verified) == (False, None, False)
    # Apollo bills in its own credits: no dollar price is guessed.
    assert spec.cost.usd_per_1000 is None and spec.licence.resale == "org_only"
    with pytest.raises(OrgScopedData):
        require_shared(spec.data_scope, "a shared cache")


def test_it_is_in_the_catalogue_and_the_platform_switch_takes_it_out(monkeypatch):
    monkeypatch.delenv(DISABLED_ENV, raising=False)
    known = catalogue()
    assert "apollo" in known.names() and known.enabled("apollo")
    assert [c.spec.name for c in known.with_capability(Capability.ENRICH_PLACE)] == ["apollo"]
    monkeypatch.setenv(DISABLED_ENV, "apollo")
    # The variable replaces the default list, so `prospeo` (off by default) is on with it.
    assert not known.enabled("apollo")
    assert "apollo" not in [c.spec.name for c in known.with_capability(Capability.ENRICH_PLACE)]


def test_the_order_of_the_step_is_the_chapters():
    assert named(["overture", "prospeo", "apollo", "google_places"]) == ["apollo", "prospeo"]
    assert named(None) == []


def test_a_company_is_one_request_for_its_phone_and_firmographics():
    apollo = FakeApollo()
    found = ask(apollo)

    assert [(r["method"], r["path"], r["params"]) for r in apollo.requests] == [("GET", ORGANIZATION, [("domain", DOMAIN)])]
    assert found.record_id == f"org-{DOMAIN}" and found.emails == []
    assert [(p.value, p.source) for p in found.phones] == [("+61290001111", "apollo")]
    assert found.attributes == {
        "estimated_num_employees": 12, "industry": "medical practice", "founded_year": 2009,
        "linkedin_url": "http://www.linkedin.com/company/smile", "technology_names": ["Shopify"],
    }  # fmt: skip


@pytest.mark.parametrize(
    ("credential", "header"),
    [(TOKEN, "Authorization"), ("a-pasted-key-not-a-real-one", "x-api-key")],
)
def test_the_credential_travels_in_a_header_as_the_connection_holds_it(credential, header):
    apollo = FakeApollo(credential=credential)
    assert ask(apollo, credential=credential) is not None
    assert [(r["header"], r["sent"]) for r in apollo.requests] == [(header, credential)]
    assert credential_of("tok", None) == "Bearer tok" and credential_of("tok", "key") == "key"
    assert credential_of(None, None) is None


def test_no_request_without_the_organisations_credential_or_without_a_cap():
    apollo = FakeApollo()
    with pytest.raises(SourceRejected):
        ask(apollo, credential=None)
    with pytest.raises(SourceBudgetExceeded):
        ask(apollo, max_calls=None)
    assert apollo.requests == []


def test_the_cap_stops_it_before_the_request_that_would_cross_it():
    apollo = FakeApollo()
    with pytest.raises(SourceBudgetExceeded):
        ask(apollo, max_calls=0)
    assert apollo.requests == []


@pytest.mark.parametrize(
    "organizations",
    [{}, {DOMAIN: organization(primary_domain="another-company.com", website_url=None)}, {DOMAIN: {"name": "no id"}}],
)
def test_a_domain_apollo_does_not_know_or_answers_for_another_company_is_no_match(organizations):
    apollo = FakeApollo(organizations=organizations)
    assert ask(apollo) is None and len(apollo.requests) == 1


def test_a_phone_that_is_not_a_number_is_left_out():
    apollo = FakeApollo(organizations={DOMAIN: organization(primary_phone={"number": "call us"}, phone="n/a")})
    assert ask(apollo).phones == []


def test_people_are_not_looked_up_unless_the_lead_asks_for_them():
    apollo = FakeApollo(people={DOMAIN: [person()]})
    assert ask(apollo).emails == [] and apollo.paths() == [ORGANIZATION]


def test_a_named_person_is_one_free_search_and_one_match_and_their_address_is_personal():
    apollo = FakeApollo(people={DOMAIN: [person("p0", email=None), person("p1")]})
    found = ask(apollo, WITH_PEOPLE)

    assert apollo.paths() == [ORGANIZATION, PEOPLE, MATCH]
    search, match = apollo.requests[1], apollo.requests[2]
    assert ("q_organization_domains_list[]", DOMAIN) in search["params"]
    assert [value for key, value in search["params"] if key == "person_seniorities[]"] == ["owner", "founder", "c_suite", "partner"]
    # The one Apollo holds an address for; no personal address and no mobile is ever asked to be revealed.
    assert match["params"] == [("id", "p1")]
    assert [(e.value, e.source, e.kind) for e in found.emails] == [(f"jane.smith@{DOMAIN}", "apollo", "personal")]
    assert found.attributes["person"] == {"name": "Jane Smith", "title": "Owner"}
    assert ApolloConnector().requests_for(WITH_PEOPLE) == 3 and ApolloConnector().requests_for(LEAD) == 1


@pytest.mark.parametrize(
    "revealed",
    [
        person(email="email_not_unlocked@domain.com"),
        person(email="jane@gmail.com"),
        person(email="jane@another-company.com"),
        person(email_status="unavailable"),
        person(email=None),
    ],
)
def test_an_address_that_is_locked_unusable_or_not_at_the_leads_domain_is_not_kept(revealed):
    listed = revealed | {"email": revealed["email"] or "x@y.z"}
    apollo = FakeApollo(people={DOMAIN: [listed]})
    apollo.people[DOMAIN] = [listed]
    # The match answers with what `revealed` holds.
    original = apollo._answer

    def answer(request: httpx.Request) -> httpx.Response:
        if str(request.url.copy_with(query=None)) == MATCH:
            apollo.requests.append({"path": MATCH})
            return httpx.Response(200, json={"person": revealed})
        return original(request)

    ctx = context(apollo)
    ctx.http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    found = asyncio.run(ApolloConnector().enrich(WITH_PEOPLE, ctx))
    assert found.emails == [] and "person" not in found.attributes and found.phones


def test_a_refusal_of_the_people_endpoints_keeps_the_companys_answer():
    apollo = FakeApollo(people={DOMAIN: [person()]}, refuse_people=True)
    found = ask(apollo, WITH_PEOPLE)
    assert found.phones and found.emails == [] and apollo.paths() == [ORGANIZATION, PEOPLE]


@pytest.mark.parametrize("status", [401, 402, 403])
def test_a_refused_connection_is_a_rejection_that_never_carries_the_credential(status):
    secret = TOKEN.removeprefix("Bearer ")
    apollo = FakeApollo(fail_next=[httpx.Response(status, json={"error": f"bad token {secret}"})])
    with pytest.raises(SourceRejected) as refused:
        ask(apollo)
    assert secret not in str(refused.value) and "[key]" in str(refused.value)


@pytest.mark.parametrize(("status", "retry"), [(429, True), (503, True), (400, False)])
def test_a_busy_or_broken_answer_is_an_error_for_this_lead_only(status, retry):
    apollo = FakeApollo(fail_next=[httpx.Response(status, headers={"retry-after": "7"}, json={})])
    with pytest.raises(SourceError) as failed:
        ask(apollo)
    assert failed.value.retry is retry and (failed.value.retry_after_s == 7 if retry else True)


def test_check_reads_the_free_profile_and_refuses_a_bad_credential():
    apollo = FakeApollo()
    asyncio.run(ApolloConnector().check(TOKEN, apollo.client()))
    assert apollo.paths() == [PROFILE]
    with pytest.raises(SourceRejected):
        asyncio.run(ApolloConnector().check("Bearer wrong", apollo.client()))


def test_the_estimate_is_at_most_one_company_request_per_place_and_no_dollars():
    from google_fakes import LEEDS

    estimate = ApolloConnector().estimate(PlaceQuery(bbox=LEEDS, expected_places=40, limit=25))
    assert (estimate.requests_min, estimate.requests_max, estimate.usd_max) == (0, 25, None)
