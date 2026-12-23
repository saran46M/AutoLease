"""
Automated pytest suite for centralized OpenRouter free-model fallback
across Lease Extraction, AI Chat (/ask/), and Contract Summary (/generate-summary/).

All LLM calls are mocked — zero paid API calls are made.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
from fastapi.testclient import TestClient
from openai import AuthenticationError, BadRequestError

import main as app_main
from services.openrouter_client import get_free_fallback_models, invoke_chat_completion


def _mock_client(outputs: list[object]) -> MagicMock:
    client = MagicMock()
    side_effects = []
    for item in outputs:
        if isinstance(item, Exception):
            side_effects.append(item)
        else:
            side_effects.append(
                SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=str(item)))]
                )
            )
    client.chat.completions.create.side_effect = side_effects
    return client


def _degraded_400() -> BadRequestError:
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    resp = httpx.Response(400, request=req)
    return BadRequestError(
        "Provider returned error",
        response=resp,
        body={
            "message": "Provider returned error",
            "code": 400,
            "metadata": {"raw": '{"status":400,"detail":"DEGRADED function cannot be invoked"}'},
        },
    )


def test_primary_model_succeeds_without_fallback():
    client = _mock_client(["Hello from primary model"])
    res = invoke_chat_completion(
        client,
        [{"role": "user", "content": "hi"}],
        temperature=0,
    )
    assert res.status == "success"
    assert res.content == "Hello from primary model"
    assert res.used_fallback is False
    assert client.chat.completions.create.call_count == 1


def test_provider_degradation_triggers_free_fallback_and_succeeds():
    client = _mock_client([_degraded_400(), "Answer from free fallback"])
    res = invoke_chat_completion(
        client,
        [{"role": "user", "content": "hi"}],
        temperature=0,
    )
    assert res.status == "success"
    assert res.content == "Answer from free fallback"
    assert res.used_fallback is True
    assert res.model_used is not None and res.model_used.endswith(":free")
    assert client.chat.completions.create.call_count == 2


def test_all_fallback_models_fail_returns_provider_unavailable():
    client = _mock_client([_degraded_400(), _degraded_400(), _degraded_400()])
    res = invoke_chat_completion(
        client,
        [{"role": "user", "content": "hi"}],
        temperature=0,
    )
    assert res.status == "error"
    assert res.error_type == "provider_unavailable"
    assert client.chat.completions.create.call_count == 3


def test_authentication_error_does_not_trigger_fallback():
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    resp = httpx.Response(401, request=req)
    client = _mock_client([AuthenticationError("Invalid API key", response=resp, body=None)])
    res = invoke_chat_completion(
        client,
        [{"role": "user", "content": "hi"}],
    )
    assert res.status == "error"
    assert res.error_type == "auth_error"
    assert client.chat.completions.create.call_count == 1


def test_non_provider_400_does_not_trigger_fallback():
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    resp = httpx.Response(400, request=req)
    err = BadRequestError("Malformed messages array", response=resp, body={"message": "Malformed messages array"})
    client = _mock_client([err])
    res = invoke_chat_completion(
        client,
        [{"role": "user", "content": "hi"}],
    )
    assert res.status == "error"
    assert res.error_type == "bad_request"
    assert client.chat.completions.create.call_count == 1


def test_paid_models_are_never_returned_as_fallbacks(monkeypatch):
    monkeypatch.setenv(
        "OPENROUTER_FALLBACK_MODELS",
        "openai/gpt-4o,nvidia/nemotron-3.5-super-vl:free,anthropic/claude-3.5-sonnet",
    )
    fallbacks = get_free_fallback_models("nvidia/nemotron-3-ultra-550b-a55b:free")
    assert fallbacks == ["nvidia/nemotron-3.5-super-vl:free"]
    assert all(m.endswith(":free") for m in fallbacks)


def _setup_doc_endpoint_mocks(monkeypatch):
    fake_user = SimpleNamespace(id=uuid.uuid4(), email="qa@example.com", name="QA")
    fake_doc = SimpleNamespace(
        id=uuid.uuid4(),
        file_type="pdf",
        filename="sample_lease.pdf",
        extraction=SimpleNamespace(
            structured_data={"Monthly Payment": "$389/month"},
            extracted_text="Monthly Payment: $389/month. Tenure: 36 months.",
        ),
    )
    app_main.app.dependency_overrides[app_main.require_authenticated_user] = lambda: fake_user
    app_main.app.dependency_overrides[app_main.get_db] = lambda: MagicMock()
    monkeypatch.setattr(app_main, "_resolve_document", lambda db, doc_id, uid: (fake_doc, None))
    return fake_doc


def test_chat_endpoint_uses_fallback_and_preserves_response_structure(monkeypatch):
    fake_doc = _setup_doc_endpoint_mocks(monkeypatch)
    mock_client = _mock_client([_degraded_400(), "Your monthly payment is $389/month."])
    monkeypatch.setattr(app_main, "client", mock_client)

    try:
        tc = TestClient(app_main.app)
        resp = tc.post(
            f"/ask/?document_id={fake_doc.id}",
            json="What is my monthly payment?",
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body == {
            "status": "success",
            "document_id": str(fake_doc.id),
            "answer": "Your monthly payment is $389/month.",
        }
    finally:
        app_main.app.dependency_overrides.clear()


def test_summary_endpoint_uses_fallback_and_preserves_response_structure(monkeypatch):
    fake_doc = _setup_doc_endpoint_mocks(monkeypatch)
    mock_client = _mock_client([_degraded_400(), "**Monthly Payment**\n- $389/month for 36 months"])
    monkeypatch.setattr(app_main, "client", mock_client)

    try:
        tc = TestClient(app_main.app)
        resp = tc.post(f"/generate-summary/?document_id={fake_doc.id}")
        assert resp.status_code == 200
        body = resp.json()
        assert body == {
            "status": "success",
            "document_id": str(fake_doc.id),
            "summary": "**Monthly Payment**\n- $389/month for 36 months",
        }
    finally:
        app_main.app.dependency_overrides.clear()
