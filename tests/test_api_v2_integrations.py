"""Integrations through `create_app()` on Postgres: connect by OAuth, map, push, read the history.

Needs PROSPEKTOR_TEST_DATABASE_URL; skipped without it. The target is the fake of `test_integration_push`.
"""

from urllib.parse import parse_qs, urlsplit

import pytest
from api_v2_fixtures import FAKE_ADMIN, FAKE_MEMBER, KEY_A, KEY_B, Stack, error_code, lead, stack, wired  # noqa: F401  (`stack` is a fixture)
from test_integration_push import NOW, FakeCrm

from prospektor.core.crypto import Sealed
from prospektor.integrations import push
from prospektor.integrations.oauth_state import MemoryStateStore
from prospektor.integrations.provider import AccountInfo, AuthSpec, ProviderError, TargetField

pytestmark = pytest.mark.asyncio
V2 = "/api/v2"
LEADS = [lead("r1", "Smile Dental", website="https://smile-push.com.au", emails=("info@smile-push.com.au",)), lead("r2", "Bay Dental")]


@pytest.fixture
def crm(stack: Stack) -> FakeCrm:
    made = FakeCrm(batch_size=100)
    stack.app.state.providers = {made.name: made}
    stack.app.state.oauth_states = MemoryStateStore()
    return made


class FakeKeyed(FakeCrm):
    """A target connected with a pasted key: the key's first part names the account it opens."""

    name = "fakekeyed"
    auth = AuthSpec(kind="api_key")

    async def validate(self, creds) -> AccountInfo:
        if not (creds.api_key or "").startswith("key-"):
            raise ProviderError("auth_expired", "The target does not know this key.")
        return AccountInfo(id=creds.api_key.split(".")[0], name="acme.example")

    async def describe_fields(self, ctx, kind) -> list[TargetField]:
        if self.fail:
            raise self.fail.pop(0)
        return [
            TargetField(name="stage", label="Stage", type="enum", required=True, options=("new", "won")),
            TargetField(name="created", label="Created", type="date", read_only=True),
            TargetField(name="prospektor_id", label="Prospektor ID", type="string", custom=True),
        ]


@pytest.fixture
def keyed(stack: Stack, crm: FakeCrm) -> FakeKeyed:
    made = FakeKeyed(batch_size=100)
    stack.app.state.providers[made.name] = made
    return made


def pasted(key: str = "key-1.secret-tail", **more) -> dict:
    return {"provider": "fakekeyed", "label": "Main account", "secret": {"api_key": key}} | more


async def connect(stack: Stack, client) -> str:
    """Walk the OAuth flow as the org's admin. Returns the connection id."""
    admin = stack.session_headers(stack.admin)
    started = await client.get(f"{V2}/integrations/fakecrm/oauth/start", headers=admin)
    assert started.status_code == 302, started.text
    state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
    back = await client.get(f"{V2}/integrations/fakecrm/oauth/callback", params={"code": "ok", "state": state}, headers=admin)
    assert back.status_code == 302, back.text
    landed = urlsplit(back.headers["location"])
    assert landed.path == "/app/integrations/fakecrm/callback"
    return parse_qs(landed.query)["connection_id"][0]


async def deliver(stack: Stack, crm: FakeCrm) -> None:
    """What `worker-enrich` does with the messages the API sent, as the worker's database role."""
    runtime = push.PushRuntime(
        sessions=stack.worker, ring=stack.settings.key_ring(), providers={crm.name: crm}, public_origin="https://app.example", now=lambda: NOW
    )
    queue: list = []

    async def enqueue(name, message, delay=None):
        queue.append(message)

    original, push.tasks.enqueue = push.tasks.enqueue, lambda q, name, message, delay=None: enqueue(name, message, delay)
    try:
        for _, name, message in stack.sent.messages:
            if name == push.PLAN:
                await push.plan(message.org_id, message.run_id, runtime)
        stack.sent.messages.clear()
        while queue:
            message = queue.pop(0)
            await push.run_batch(message.org_id, message.run_id, message.batch_no, runtime)
    finally:
        push.tasks.enqueue = original


async def test_connecting_stores_sealed_credentials_and_never_returns_them(stack: Stack, crm: FakeCrm):
    async with stack.client() as client:
        connection_id = await connect(stack, client)
        listed = (await client.get(f"{V2}/connections", headers=KEY_A)).json()["data"]
        offered = (await client.get(f"{V2}/integrations", headers=KEY_A)).json()["data"]
        mapped = (await client.get(f"{V2}/connections/{connection_id}/mappings", headers=KEY_A)).json()

    assert [(row["id"], row["status"], row["external_account_name"]) for row in listed] == [(connection_id, "active", "acme.example")]
    assert "credentials" not in "".join(listed[0]) or listed[0]["credentials_hint"] is None
    assert [(row["name"], row["auth_kinds"], row["capabilities"]) for row in offered] == [("fakecrm", ["oauth2"], ["push"])]
    assert len(mapped["data"]) == 5 and all(row["is_default"] for row in mapped["data"])
    stored = await stack.scalar("SELECT credentials_enc FROM connections WHERE id = :id", id=connection_id)
    assert b"rt" not in bytes(stored) and b"at" not in bytes(stored)[:2]
    key_id = await stack.scalar("SELECT credentials_key_id FROM connections WHERE id = :id", id=connection_id)
    assert Sealed(key_id, bytes(stored)).key_id in stack.settings.key_ring().key_ids
    audited = await stack.scalar("SELECT count(*) FROM audit_log WHERE action = 'connection.created' AND target_id = :id", id=connection_id)
    assert audited == 1


async def test_only_an_admin_session_may_connect_and_a_state_answers_one_callback_of_its_own_session(stack: Stack, crm: FakeCrm):
    async with stack.client() as client:
        member = await client.get(f"{V2}/integrations/fakecrm/oauth/start", headers=stack.session_headers(stack.member))
        by_key = await client.get(f"{V2}/integrations/fakecrm/oauth/start", headers=KEY_A)
        unknown = await client.get(f"{V2}/integrations/nope/oauth/start", headers=stack.session_headers(stack.admin))
        connection_id = await connect(stack, client)
        admin = stack.session_headers(stack.admin)
        started = await client.get(f"{V2}/integrations/fakecrm/oauth/start", headers=admin)
        state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
        first = await client.get(f"{V2}/integrations/fakecrm/oauth/callback", params={"code": "ok", "state": state}, headers=admin)
        replay = await client.get(f"{V2}/integrations/fakecrm/oauth/callback", params={"code": "ok", "state": state}, headers=admin)
        forged = await client.get(f"{V2}/integrations/fakecrm/oauth/callback", params={"code": "ok", "state": "made-up"}, headers=admin)

    assert error_code(member) == (403, "forbidden")
    assert by_key.status_code == 403 and unknown.status_code == 404
    # The same account connected again is the same connection.
    assert parse_qs(urlsplit(first.headers["location"]).query)["connection_id"] == [connection_id]
    assert error_code(replay) == (400, "bad_request") and error_code(forged) == (400, "bad_request")
    assert await stack.scalar("SELECT count(*) FROM connections WHERE org_id = :org", org=stack.org_a) == 1


async def test_a_refused_code_and_a_declined_consent_land_on_the_dashboard_with_the_reason(stack: Stack, crm: FakeCrm):
    admin = stack.session_headers(stack.admin)
    async with stack.client() as client:
        landed = []
        for params in ({"code": "bad"}, {"error": "access_denied"}):
            started = await client.get(f"{V2}/integrations/fakecrm/oauth/start", headers=admin)
            state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
            back = await client.get(f"{V2}/integrations/fakecrm/oauth/callback", params=params | {"state": state}, headers=admin)
            landed.append(parse_qs(urlsplit(back.headers["location"]).query)["error"][0])

    assert landed == ["auth_expired", "access_denied"]
    assert await stack.scalar("SELECT count(*) FROM connections WHERE org_id = :org", org=stack.org_a) == 0


async def test_a_push_is_previewed_accepted_done_by_the_worker_and_read_back(stack: Stack, crm: FakeCrm):
    search_id, lead_ids = await stack.seed_search(stack.org_a, LEADS)
    async with stack.client() as client:
        connection_id = await connect(stack, client)
        body = {"selection": {"search_id": search_id}}
        preview = (await client.post(f"{V2}/connections/{connection_id}/pushes/preview", json=body, headers=KEY_A)).json()
        accepted = await client.post(f"{V2}/connections/{connection_id}/pushes", json=body, headers=KEY_A | {"Idempotency-Key": "push-1"})
        again = await client.post(f"{V2}/connections/{connection_id}/pushes", json=body, headers=KEY_A | {"Idempotency-Key": "push-1"})
        run_id = accepted.json()["id"]
        assert crm.calls == []

        await deliver(stack, crm)

        run = (await client.get(f"{V2}/sync-runs/{run_id}", headers=KEY_A)).json()
        items = (await client.get(f"{V2}/sync-runs/{run_id}/items", headers=KEY_A)).json()["data"]
        runs = (await client.get(f"{V2}/sync-runs", params={"search_id": search_id, "include_total": "true"}, headers=KEY_A)).json()
        nothing = await client.post(f"{V2}/sync-runs/{run_id}/retry", headers=KEY_A)
        ended = await client.post(f"{V2}/sync-runs/{run_id}/cancel", headers=KEY_A)

    assert (preview["total"], preview["will_send"], preview["skipped"]) == (2, 3, [])
    assert preview["records"][0]["payload"]["name"] == "Smile Dental" and crm.records
    assert (accepted.status_code, again.status_code, again.json()["id"]) == (202, 202, run_id)
    assert accepted.headers["location"] == f"/api/v2/sync-runs/{run_id}"
    assert (run["status"], run["provider"], run["created_count"], run["total_items"]) == ("succeeded", "fakecrm", 3, 3)
    assert sorted((item["lead_name"], item["object_kind"], item["status"]) for item in items) == [
        ("Bay Dental", "company", "created"),
        ("Smile Dental", "company", "created"),
        ("Smile Dental", "contact", "created"),
    ]
    assert (runs["total"], [row["id"] for row in runs["data"]]) == (1, [run_id])
    assert error_code(nothing) == (409, "conflict") and error_code(ended) == (409, "conflict")


async def test_a_failed_record_can_be_sent_again_as_a_child_run(stack: Stack, crm: FakeCrm):
    search_id, _ = await stack.seed_search(stack.org_a, LEADS)
    crm.reject = {"Bay Dental"}
    async with stack.client() as client:
        connection_id = await connect(stack, client)
        first = (await client.post(f"{V2}/connections/{connection_id}/pushes", json={"selection": {"search_id": search_id}}, headers=KEY_A)).json()
        await deliver(stack, crm)
        failed = (await client.get(f"{V2}/sync-runs/{first['id']}/items", params={"status": "failed"}, headers=KEY_A)).json()["data"]
        crm.reject = set()
        retried = await client.post(f"{V2}/sync-runs/{first['id']}/retry", headers=KEY_A)
        await deliver(stack, crm)
        child = (await client.get(f"{V2}/sync-runs/{retried.json()['id']}", headers=KEY_A)).json()

    assert [(item["lead_name"], item["error_code"]) for item in failed] == [("Bay Dental", "invalid_value")]
    assert (retried.status_code, child["parent_run_id"], child["trigger"]) == (202, first["id"], "retry")
    assert (child["status"], child["created_count"], child["total_items"]) == ("succeeded", 1, 1)


async def test_a_mapping_is_replaced_checked_and_reset(stack: Stack, crm: FakeCrm):
    admin = stack.session_headers(stack.admin)
    async with stack.client() as client:
        connection_id = await connect(stack, client)
        path = f"{V2}/connections/{connection_id}/mappings"
        key = {"object_kind": "company", "target_field": "prospektor_id", "source_field": "prospektor_id"}
        owner = {"object_kind": "company", "target_field": "owner", "constant_value": "42"}
        saved = await client.put(path, json={"mappings": [key, owner]}, headers=admin)
        unknown = await client.put(path, json={"mappings": [key | {"source_field": "nope"}]}, headers=admin)
        no_key = await client.put(path, json={"mappings": [key | {"enabled": False}]}, headers=admin)
        by_member = await client.put(path, json={"mappings": [key]}, headers=stack.session_headers(stack.member))
        reset = await client.post(f"{path}/reset", headers=admin)

    assert [(row["target_field"], row["is_default"]) for row in saved.json()["data"]] == [("prospektor_id", False), ("owner", False)]
    assert error_code(unknown) == (422, "validation_failed") and error_code(no_key) == (422, "validation_failed")
    assert error_code(by_member) == (403, "forbidden")
    assert len(reset.json()["data"]) == 5


async def test_a_connection_is_renamed_tested_and_disconnected(stack: Stack, crm: FakeCrm):
    admin = stack.session_headers(stack.admin)
    async with stack.client() as client:
        connection_id = await connect(stack, client)
        path = f"{V2}/connections/{connection_id}"
        renamed = await client.patch(path, json={"label": "Main portal", "settings": {"contact_policy": "company_only"}}, headers=admin)
        pasted = await client.patch(path, json={"secret": {"api_key": "x"}}, headers=admin)
        tested = await client.post(f"{path}/test", headers=admin)
        crm.fail_validate = ProviderError("auth_expired", "revoked at the vendor")
        broken = await client.post(f"{path}/test", headers=admin)
        refused = await client.post(f"{path}/pushes", json={"selection": {"ids": ["lead_x"]}}, headers=KEY_A)
        gone = await client.request("DELETE", path, headers=admin)
        after = (await client.get(path, headers=KEY_A)).json()
        again = await client.request("DELETE", path, headers=admin)
        other_org = await client.get(path, headers=KEY_B)

    assert (renamed.json()["label"], renamed.json()["settings"]["contact_policy"]) == ("Main portal", "company_only")
    assert error_code(pasted) == (422, "validation_failed")
    assert tested.json()["ok"] is True and broken.json()["ok"] is False
    assert error_code(refused) == (409, "conflict")
    assert (gone.status_code, after["status"], crm.revoked) == (204, "disconnected", True)
    assert again.status_code == 404 and other_org.status_code == 404
    assert await stack.scalar("SELECT credentials_enc FROM connections WHERE id = :id", id=connection_id) is None


async def test_a_pasted_key_is_checked_sealed_and_shown_only_by_its_last_four_characters(stack: Stack, keyed: FakeKeyed):
    admin = stack.session_headers(stack.admin)
    async with stack.client() as client:
        offered = {row["name"]: row for row in (await client.get(f"{V2}/integrations", headers=KEY_A)).json()["data"]}
        refused = await client.post(f"{V2}/connections", json=pasted("nope"), headers=admin)
        created = await client.post(f"{V2}/connections", json=pasted(settings={"contact_policy": "company_only"}), headers=admin)
        same_account = await client.post(f"{V2}/connections", json=pasted("key-1.another"), headers=admin)
        by_member = await client.post(f"{V2}/connections", json=pasted("key-2.x"), headers=stack.session_headers(stack.member))
        by_key = await client.post(f"{V2}/connections", json=pasted("key-2.x"), headers=KEY_A)
        connection = created.json()
        mapped = (await client.get(f"{V2}/connections/{connection['id']}/mappings", headers=KEY_A)).json()["data"]

    assert offered["fakekeyed"]["secret_fields"] == [{"name": "api_key", "label": "Api key", "secret": True}]
    assert offered["fakecrm"]["secret_fields"] == []
    assert error_code(refused) == (422, "validation_failed") and "secret" in refused.json()["error"]["fields"]
    assert created.status_code == 201, created.text
    assert (connection["auth_kind"], connection["status"], connection["label"]) == ("api_key", "active", "Main account")
    assert (connection["credentials_hint"], connection["external_account_id"]) == ("tail", "key-1")
    assert connection["settings"] == {"contact_policy": "company_only"} and "secret-tail" not in created.text
    assert error_code(same_account) == (409, "conflict") and same_account.json()["error"]["details"] == {"connection_id": connection["id"]}
    assert error_code(by_member) == (403, "forbidden") and by_key.status_code == 403
    assert len(mapped) == 5 and all(row["is_default"] for row in mapped)
    stored = await stack.scalar("SELECT credentials_enc FROM connections WHERE id = :id", id=connection["id"])
    assert b"secret-tail" not in bytes(stored)
    assert await stack.scalar("SELECT count(*) FROM connections WHERE org_id = :org AND provider = 'fakekeyed'", org=stack.org_a) == 1
    assert await stack.scalar("SELECT count(*) FROM audit_log WHERE action = 'connection.created' AND target_id = :id", id=connection["id"]) == 1


async def test_a_provider_whose_terms_need_it_is_connected_only_with_the_acknowledgement(stack: Stack, keyed: FakeKeyed):
    keyed.auth = AuthSpec(kind="api_key", needs_acknowledgement=True)
    admin = stack.session_headers(stack.admin)
    async with stack.client() as client:
        without = await client.post(f"{V2}/connections", json=pasted(), headers=admin)
        created = await client.post(f"{V2}/connections", json=pasted(acknowledgement_version="2026-10"), headers=admin)

    assert error_code(without) == (422, "validation_failed") and "acknowledgement_version" in without.json()["error"]["fields"]
    recorded = await stack.scalar("SELECT acknowledgement FROM connections WHERE id = :id", id=created.json()["id"])
    assert (recorded["text_version"], recorded["user_id"]) == ("2026-10", stack.admin.user_id)


async def test_a_new_pasted_key_replaces_the_old_one_on_the_same_connection(stack: Stack, keyed: FakeKeyed):
    admin = stack.session_headers(stack.admin)
    async with stack.client() as client:
        connection_id = (await client.post(f"{V2}/connections", json=pasted(), headers=admin)).json()["id"]
        path = f"{V2}/connections/{connection_id}"
        before = await stack.scalar("SELECT credentials_enc FROM connections WHERE id = :id", id=connection_id)
        rotated = await client.patch(path, json={"secret": {"api_key": "key-1.rotated-9876"}}, headers=admin)  # gitleaks:allow
        other_account = await client.patch(path, json={"secret": {"api_key": "key-2.x"}}, headers=admin)
        bad = await client.patch(path, json={"secret": {"api_key": "nope"}}, headers=admin)
        wrong_field = await client.patch(path, json={"secret": {"webhook_url": "https://example.com"}}, headers=admin)

    assert (rotated.status_code, rotated.json()["credentials_hint"]) == (200, "9876")
    assert [error_code(answer) for answer in (other_account, bad, wrong_field)] == [(422, "validation_failed")] * 3
    after = await stack.scalar("SELECT credentials_enc FROM connections WHERE id = :id", id=connection_id)
    assert bytes(after) != bytes(before)
    assert await stack.scalar("SELECT credentials_version FROM connections WHERE id = :id", id=connection_id) == 2


async def test_the_targets_writable_fields_are_read_live_for_the_mapping_editor(stack: Stack, crm: FakeCrm, keyed: FakeKeyed):
    admin = stack.session_headers(stack.admin)
    async with stack.client() as client:
        connection_id = (await client.post(f"{V2}/connections", json=pasted(), headers=admin)).json()["id"]
        path = f"{V2}/connections/{connection_id}/fields"
        listed = await client.get(path, params={"object_kind": "company"}, headers=admin)
        no_such_object = await client.get(path, params={"object_kind": "row"}, headers=admin)
        by_key = await client.get(path, params={"object_kind": "company"}, headers=KEY_A)
        keyed.fail = [ProviderError("target_error", "down")]
        down = await client.get(path, params={"object_kind": "company"}, headers=admin)
        keyed.fail = [ProviderError("auth_expired", "key revoked")]
        revoked = await client.get(path, params={"object_kind": "company"}, headers=admin)
        after = await client.get(path, params={"object_kind": "company"}, headers=admin)

    assert listed.json()["data"] == [
        {"name": "stage", "label": "Stage", "type": "enum", "required": True, "custom": False, "options": ["new", "won"]},
        {"name": "prospektor_id", "label": "Prospektor ID", "type": "string", "required": False, "custom": True, "options": None},
    ]
    assert error_code(no_such_object) == (422, "validation_failed") and by_key.status_code == 403
    assert error_code(down) == (503, "unavailable")
    assert error_code(revoked) == (409, "conflict") and error_code(after) == (409, "conflict")
    assert await stack.scalar("SELECT status FROM connections WHERE id = :id", id=connection_id) == "needs_reauth"


# What a pasted connection is refused for before anything is stored (no database)


async def test_a_pasted_secret_is_refused_for_an_unknown_provider_an_oauth_one_and_a_wrong_field(tmp_path):
    made = wired(tmp_path)
    made.app.state.providers = {"fakecrm": FakeCrm(), "fakekeyed": FakeKeyed()}
    admin = made.session_headers(FAKE_ADMIN)
    bodies = {
        "provider": pasted() | {"provider": "nope"},
        "secret": pasted() | {"provider": "fakecrm"},
        "secret.api_key": pasted() | {"secret": {}},
        "secret.webhook_url": pasted() | {"secret": {"api_key": "key-1.x", "webhook_url": "https://example.com"}},
        "send_test": pasted(send_test=True),
    }
    async with made.client() as client:
        answers = {field: await client.post(f"{V2}/connections", json=body, headers=admin) for field, body in bodies.items()}
        unknown_field = await client.post(f"{V2}/connections", json=pasted(extra=1), headers=admin)
        by_member = await client.post(f"{V2}/connections", json=pasted(), headers=made.session_headers(FAKE_MEMBER))

    for field, answer in answers.items():
        assert error_code(answer) == (422, "validation_failed") and list(answer.json()["error"]["fields"]) == [field], field
    assert error_code(unknown_field) == (422, "validation_failed") and error_code(by_member) == (403, "forbidden")
