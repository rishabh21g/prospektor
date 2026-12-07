"""The running API against its access contract and its OpenAPI document, whole set to whole set.

The contract is `tests/api_v2_contract.py`: every endpoint with its access rule and marks. The API is read
through the OpenAPI document `create_app()` generates, and the committed snapshot in `docs/api/openapi.json`
(which the docs site renders as the reference) must equal it. Nothing here needs Postgres or Redis.
"""

import re
from pathlib import Path
from typing import Any

import pytest
from api_v2_fixtures import (
    ReferenceRow,
    bare_app,
    declared_access,
    mounted_routes,
    reference_rows,
)

from prospektor.interfaces.api_v2 import openapi
from prospektor.interfaces.api_v2.policy import API_PREFIX, DEFAULT_POLICY

ROOT = Path(__file__).parent.parent
PACKAGE = ROOT / "prospektor"
Key = tuple[str, str]

# Mounted under `/api/v2` and deliberately outside the contract and the document.
UNDOCUMENTED = {
    ("GET", "/objects/{}"): "the local object store's signed links: what a bucket's own endpoint does",
    ("GET", "/openapi.json"): "the document itself",
    ("GET", "/docs"): "interactive docs, off in production",
}


@pytest.fixture(scope="module")
def document() -> dict[str, Any]:
    return openapi.document()


@pytest.fixture(scope="module")
def reference() -> dict[Key, ReferenceRow]:
    return {row.key: row for row in reference_rows()}


def _template(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path)


def _operations(document: dict[str, Any]) -> dict[Key, dict[str, Any]]:
    found = {}
    for path, item in document["paths"].items():
        for method, operation in item.items():
            found[method.upper(), _template(path.removeprefix(API_PREFIX))] = operation | {"path": path}
    return found


def _schemas(document: dict[str, Any]) -> dict[str, Any]:
    return document["components"]["schemas"]


def _ref_name(schema: dict[str, Any]) -> str | None:
    return schema["$ref"].rsplit("/", 1)[-1] if "$ref" in schema else None


def _json_body(operation: dict[str, Any], status: str) -> dict[str, Any] | None:
    content = operation["responses"].get(status, {}).get("content", {})
    return content.get("application/json", {}).get("schema")


# The route set


def test_every_contract_endpoint_is_mounted_and_documented(reference, document) -> None:
    assert set(reference) == set(_operations(document))
    assert len(reference) == 121


def test_every_mounted_route_is_in_the_contract_and_in_the_document(reference, document) -> None:
    app = bare_app()
    documented, everything = mounted_routes(app), mounted_routes(app, documented_only=False)

    assert set(documented) == set(_operations(document))
    assert set(documented) <= set(reference), sorted(set(documented) - set(reference))
    assert set(everything) - set(documented) == set(UNDOCUMENTED)


def test_access_and_idempotency_marks_agree_for_every_route(reference) -> None:
    routes = mounted_routes(bare_app())
    for key, row in reference.items():
        policy = getattr(routes[key], "__pk_route_policy__", DEFAULT_POLICY)
        assert declared_access(routes[key]) == row.access, key
        assert policy.idempotent == ("I" in row.marks), key


def test_path_parameters_agree(document) -> None:
    for key, operation in _operations(document).items():
        in_path = re.findall(r"\{(\w+)\}", operation["path"])
        declared = [parameter["name"] for parameter in operation.get("parameters", ()) if parameter["in"] == "path"]
        assert sorted(declared) == sorted(in_path), key


# Status codes


def test_every_listed_error_answers_with_the_envelope(document) -> None:
    for key, operation in _operations(document).items():
        if key == ("GET", "/ready"):
            continue  # its 503 is a readiness body, not the envelope
        for status, response in operation["responses"].items():
            if "x-error-codes" in response:
                assert _ref_name(_json_body(operation, status) or {}) == "ErrorEnvelope", (key, status)


def test_every_route_may_answer_with_the_envelope_and_none_with_fastapis_own(document) -> None:
    for key, operation in _operations(document).items():
        assert _ref_name(_json_body(operation, "default") or {}) == "ErrorEnvelope", key
    assert not {"HTTPValidationError", "ValidationError"} & set(_schemas(document))


def test_every_listed_error_code_is_raised_somewhere(document) -> None:
    source = "\n".join(path.read_text(encoding="utf-8") for path in PACKAGE.rglob("*.py"))
    for key, operation in _operations(document).items():
        for status, response in operation["responses"].items():
            for code in response.get("x-error-codes", ()):
                assert re.fullmatch(r"[a-z_]+", code), (key, status, code)
                assert f'"{code}"' in source, f"{key}: nothing raises `{code}`"


def test_the_ready_endpoint_documents_its_degraded_answer(document) -> None:
    ready = _operations(document)["GET", "/ready"]
    assert _ref_name(_json_body(ready, "503")) == _ref_name(_json_body(ready, "200")) == "Readiness"


# Parameters, operations and media types


def test_only_the_endpoints_marked_t_take_include_total(reference, document) -> None:
    operations = _operations(document)
    takes = {key for key, operation in operations.items() if any(p["name"] == "include_total" for p in operation.get("parameters", ()))}
    assert takes == {key for key, row in reference.items() if "T" in row.marks}


def test_operation_ids_are_short_and_unique(document) -> None:
    ids = [operation["operationId"] for operation in _operations(document).values()]
    assert len(set(ids)) == len(ids)
    assert all(re.fullmatch(r"[a-z_]+", operation_id) and "api_v2" not in operation_id for operation_id in ids)
    # No component is named after its module, which is what two classes of one name produce.
    assert not [name for name in _schemas(document) if "__" in name]


def test_streamed_answers_name_their_media_type(document) -> None:
    operations = _operations(document)
    assert "text/event-stream" in operations["GET", "/searches/{}/events"]["responses"]["200"]["content"]
    assert "text/csv" in operations["GET", "/searches/{}/export.csv"]["responses"]["200"]["content"]


# The snapshot


def test_the_committed_snapshot_is_the_running_api(tmp_path, capsys) -> None:
    snapshot = ROOT / openapi.SNAPSHOT
    assert snapshot.read_text(encoding="utf-8") == openapi.render(), (
        "docs/api/openapi.json is stale: run `uv run python -m prospektor.interfaces.api_v2.openapi`"
    )
    assert openapi.main([str(snapshot), "--check"]) == 0

    stale = tmp_path / "openapi.json"
    assert openapi.main([str(stale), "--check"]) == 1
    stale.write_text("{}", encoding="utf-8")
    assert openapi.main([str(stale), "--check"]) == 1
    assert openapi.main([str(stale)]) == 0 and openapi.main([str(stale), "--check"]) == 0


def test_the_document_does_not_depend_on_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    before = openapi.render()
    monkeypatch.setenv("PROSPEKTOR_ENV", "prod")
    monkeypatch.setenv("PROSPEKTOR_FEATURES", "scoring")
    monkeypatch.setenv("PROSPEKTOR_EXPORT_SYNC_ROWS", "5")
    assert openapi.render() == before
