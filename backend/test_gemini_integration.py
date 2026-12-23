"""
Automated pytest suite for Google Gemini primary provider & OpenRouter fallback
across Lease Extraction, AI Chat (/ask/), and Contract Summary (/generate-summary/).

All provider calls are mocked — zero paid API calls are made.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from google.genai import errors as genai_errors
from openai import BadRequestError

import main as app_main
from services.ai_provider import invoke_ai_completion
from services.gemini_client import (
    DEFAULT_GEMINI_MODEL,
    create_gemini_client,
    invoke_gemini_completion,
)
from services.lease_extractor import extract_lease_data


def _mock_gemini_client(outputs: list[object]) -> MagicMock:
    client = MagicMock()
    side_effects = []
    for item in outputs:
        if isinstance(item, Exception):
            side_effects.append(item)
        else:
            side_effects.append(SimpleNamespace(text=str(item)))
    client.models.generate_content.side_effect = side_effects
    return client


def _mock_openrouter_client(outputs: list[object]) -> MagicMock:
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


def _genai_api_error(code: int, status: str, message: str) -> genai_errors.APIError:
    return genai_errors.APIError(
        code=code,
        response_json={"error": {"code": code, "status": status, "message": message}},
        response=None,
    )


def test_gemini_client_initialization(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        create_gemini_client()

    client = create_gemini_client(api_key="test-key-not-real")
    assert client is not None


def test_successful_gemini_text_response_skips_openrouter(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setenv("AI_PROVIDER", "auto")
    gem_client = _mock_gemini_client(["Hello from Gemini"])
    or_client = _mock_openrouter_client(["Should not be called"])

    res = invoke_ai_completion(
        or_client,
        [{"role": "system", "content": "Be concise."}, {"role": "user", "content": "Hi"}],
        gemini_client=gem_client,
    )
    assert res.status == "success"
    assert res.provider_used == "gemini"
    assert res.model_used == DEFAULT_GEMINI_MODEL
    assert res.content == "Hello from Gemini"
    assert res.used_fallback is False
    assert or_client.chat.completions.create.call_count == 0


def test_gemini_extraction_response_and_schema_validation(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    payload = {
        "Agreement Number": "CLA-GEM-100",
        "Vehicle Brand": "Honda",
        "Vehicle Model": "Civic",
        "Vehicle Year": "2025",
        "Vehicle VIN": "1HGBH41JXMN109186",
        "Monthly Payment": "$389/month",
        "Tenure": "36 months",
        "Allowed Mileage": "12,000 miles/year",
        "Excess Mileage Fee": "$0.20 per mile",
        "Early Termination Fee": "$450",
        "Interest Rate": "4.2%",
        "Down Payment": "$2,500",
    }
    gem_client = _mock_gemini_client([json.dumps(payload)])
    or_client = _mock_openrouter_client([])

    result = extract_lease_data(
        or_client,
        "Lease Agreement CLA-GEM-100 for 2025 Honda Civic.",
        gemini_client=gem_client,
    )
    assert result.status == "success"
    assert result.lease is not None
    assert result.lease.monthly_payment.value == 389
    assert result.lease.monthly_payment.unit == "USD/month"
    assert result.lease.tenure.value == 36
    assert or_client.chat.completions.create.call_count == 0


def _setup_doc_endpoint(monkeypatch):
    fake_user = SimpleNamespace(id=uuid.uuid4(), email="qa@example.com", name="QA")
    fake_doc = SimpleNamespace(
        id=uuid.uuid4(),
        file_type="pdf",
        filename="gemini_lease.pdf",
        extraction=SimpleNamespace(
            structured_data={"Monthly Payment": "$389/month"},
            extracted_text="Monthly Payment: $389/month for 36 months.",
        ),
    )
    app_main.app.dependency_overrides[app_main.require_authenticated_user] = lambda: fake_user
    app_main.app.dependency_overrides[app_main.get_db] = lambda: MagicMock()
    monkeypatch.setattr(app_main, "_resolve_document", lambda db, doc_id, uid: (fake_doc, None))
    return fake_doc


def test_chatbot_endpoint_uses_gemini_when_configured(monkeypatch):
    fake_doc = _setup_doc_endpoint(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AI_PROVIDER", "auto")
    gem_client = _mock_gemini_client(["Your monthly payment is $389/month."])
    monkeypatch.setattr("services.gemini_client.create_gemini_client", lambda **kw: gem_client)
    monkeypatch.setattr(app_main, "client", object())

    try:
        tc = TestClient(app_main.app)
        resp = tc.post(f"/ask/?document_id={fake_doc.id}", json="What is my monthly payment?")
        assert resp.status_code == 200
        assert resp.json() == {
            "status": "success",
            "document_id": str(fake_doc.id),
            "answer": "Your monthly payment is $389/month.",
        }
    finally:
        app_main.app.dependency_overrides.clear()


def test_summary_endpoint_uses_gemini_when_configured(monkeypatch):
    fake_doc = _setup_doc_endpoint(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AI_PROVIDER", "auto")
    gem_client = _mock_gemini_client(["**Monthly Payment**\n- $389/month"])
    monkeypatch.setattr("services.gemini_client.create_gemini_client", lambda **kw: gem_client)
    monkeypatch.setattr(app_main, "client", object())

    try:
        tc = TestClient(app_main.app)
        resp = tc.post(f"/generate-summary/?document_id={fake_doc.id}")
        assert resp.status_code == 200
        assert resp.json() == {
            "status": "success",
            "document_id": str(fake_doc.id),
            "summary": "**Monthly Payment**\n- $389/month",
        }
    finally:
        app_main.app.dependency_overrides.clear()


def test_gemini_provider_failure_falls_back_to_openrouter(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AI_PROVIDER", "auto")
    gem_client = _mock_gemini_client([_genai_api_error(503, "UNAVAILABLE", "Service unavailable")])
    or_client = _mock_openrouter_client(["Fallback answer from OpenRouter"])

    res = invoke_ai_completion(
        or_client,
        [{"role": "user", "content": "Explain mileage"}],
        gemini_client=gem_client,
    )
    assert res.status == "success"
    assert res.provider_used == "openrouter"
    assert res.used_fallback is True
    assert res.content == "Fallback answer from OpenRouter"
    assert or_client.chat.completions.create.call_count == 1


def test_gemini_auth_failure_does_not_fallback_to_openrouter(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "invalid-key")
    monkeypatch.setenv("AI_PROVIDER", "auto")
    gem_client = _mock_gemini_client([_genai_api_error(400, "INVALID_ARGUMENT", "API key not valid. API_KEY_INVALID")])
    or_client = _mock_openrouter_client(["Should not be reached"])

    res = invoke_ai_completion(
        or_client,
        [{"role": "user", "content": "Explain mileage"}],
        gemini_client=gem_client,
    )
    assert res.status == "error"
    assert res.provider_used == "gemini"
    assert res.error_type == "auth_error"
    assert or_client.chat.completions.create.call_count == 0


def test_gemini_quota_and_rate_limit_classification_and_fallback(monkeypatch):
    gem_quota = _mock_gemini_client([_genai_api_error(429, "RESOURCE_EXHAUSTED", "Quota exceeded")])
    direct = invoke_gemini_completion([{"role": "user", "content": "hi"}], client=gem_quota)
    assert direct.status == "error"
    assert direct.error_type == "quota_exceeded"
    assert direct.allow_fallback is True

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AI_PROVIDER", "auto")
    gem_rate = _mock_gemini_client([_genai_api_error(429, "RESOURCE_EXHAUSTED", "Too many requests")])
    or_client = _mock_openrouter_client(["OpenRouter handled rate-limited Gemini"])
    res = invoke_ai_completion(or_client, [{"role": "user", "content": "hi"}], gemini_client=gem_rate)
    assert res.status == "success"
    assert res.provider_used == "openrouter"
    assert res.used_fallback is True


def test_both_providers_failing_returns_safe_error(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AI_PROVIDER", "auto")
    gem_client = _mock_gemini_client([TimeoutError("Gemini timed out")])
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    resp = httpx.Response(400, request=req)
    bad_req = BadRequestError("Malformed request", response=resp, body={"message": "Malformed request"})
    or_client = _mock_openrouter_client([bad_req])

    res = invoke_ai_completion(
        or_client,
        [{"role": "user", "content": "hi"}],
        gemini_client=gem_client,
    )
    assert res.status == "error"
    assert res.error_type == "bad_request"
    assert "test-key-not-real" not in (res.error_message or "")


def test_missing_gemini_key_uses_openrouter(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("AI_PROVIDER", "auto")
    or_client = _mock_openrouter_client(["OpenRouter response when no Gemini key"])

    res = invoke_ai_completion(
        or_client,
        [{"role": "user", "content": "hi"}],
    )
    assert res.status == "success"
    assert res.provider_used == "openrouter"
    assert res.content == "OpenRouter response when no Gemini key"


def test_gemini_only_mode_blocks_openrouter_fallback_on_failure(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    gem_client = _mock_gemini_client([_genai_api_error(503, "UNAVAILABLE", "Service unavailable")])
    or_client = _mock_openrouter_client(["Should NEVER be called in gemini-only mode"])

    res = invoke_ai_completion(
        or_client,
        [{"role": "user", "content": "Explain mileage"}],
        gemini_client=gem_client,
    )
    assert res.status == "error"
    assert res.provider_used == "gemini"
    assert res.error_type == "provider_unavailable"
    assert or_client.chat.completions.create.call_count == 0


def test_gemini_only_mode_succeeds_for_extraction_chat_and_summary(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    or_client = _mock_openrouter_client(["Should not be called"])

    # Extraction
    gem_ext = _mock_gemini_client([json.dumps({"Monthly Payment": "$389/month", "Tenure": "36 months"})])
    ext_res = extract_lease_data(or_client, "Monthly Payment: $389/month", gemini_client=gem_ext)
    assert ext_res.status == "success"
    assert ext_res.data["Monthly Payment"] == "$389/month"
    assert or_client.chat.completions.create.call_count == 0

    # Chat & Summary via FastAPI endpoints
    fake_doc = _setup_doc_endpoint(monkeypatch)
    gem_ep = _mock_gemini_client([
        "Your payment is $389/month.",
        "**Monthly Payment**\n- $389/month",
    ])
    monkeypatch.setattr("services.gemini_client.create_gemini_client", lambda **kw: gem_ep)
    monkeypatch.setattr(app_main, "client", object())
    try:
        tc = TestClient(app_main.app)
        r_chat = tc.post(f"/ask/?document_id={fake_doc.id}", json="Monthly payment?")
        assert r_chat.status_code == 200
        assert r_chat.json()["answer"] == "Your payment is $389/month."

        r_sum = tc.post(f"/generate-summary/?document_id={fake_doc.id}")
        assert r_sum.status_code == 200
        assert r_sum.json()["summary"] == "**Monthly Payment**\n- $389/month"
    finally:
        app_main.app.dependency_overrides.clear()


def test_auto_mode_falls_back_for_extraction_chat_and_summary(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AI_PROVIDER", "auto")

    # 1. Extraction fallback
    gem_fail = _mock_gemini_client([_genai_api_error(503, "UNAVAILABLE", "Service unavailable")])
    or_ext = _mock_openrouter_client([json.dumps({"Monthly Payment": "$389/month", "Tenure": "36 months"})])
    ext_res = extract_lease_data(or_ext, "Monthly Payment: $389/month", gemini_client=gem_fail)
    assert ext_res.status == "success"
    assert ext_res.data["Monthly Payment"] == "$389/month"
    assert or_ext.chat.completions.create.call_count == 1

    # 2 & 3. Chat & Summary fallback via FastAPI endpoints
    fake_doc = _setup_doc_endpoint(monkeypatch)
    gem_ep_fail = _mock_gemini_client([
        _genai_api_error(503, "UNAVAILABLE", "Service unavailable"),
        _genai_api_error(503, "UNAVAILABLE", "Service unavailable"),
    ])
    or_ep = _mock_openrouter_client([
        "Fallback answer: $389/month.",
        "**Fallback Summary**\n- $389/month",
    ])
    monkeypatch.setattr("services.gemini_client.create_gemini_client", lambda **kw: gem_ep_fail)
    monkeypatch.setattr(app_main, "client", or_ep)
    try:
        # Note: use a fresh non-NonCallableMock wrapper so ai_provider tries Gemini first then falls back to or_ep
        class OpenRouterWrapper:
            def __init__(self, inner):
                self.chat = SimpleNamespace(
                    completions=SimpleNamespace(create=lambda **kw: inner.chat.completions.create(**kw))
                )

        monkeypatch.setattr(app_main, "client", OpenRouterWrapper(or_ep))
        tc = TestClient(app_main.app)
        r_chat = tc.post(f"/ask/?document_id={fake_doc.id}", json="Monthly payment?")
        assert r_chat.status_code == 200
        assert r_chat.json()["answer"] == "Fallback answer: $389/month."

        r_sum = tc.post(f"/generate-summary/?document_id={fake_doc.id}")
        assert r_sum.status_code == 200
        assert r_sum.json()["summary"] == "**Fallback Summary**\n- $389/month"
        assert or_ep.chat.completions.create.call_count == 2
    finally:
        app_main.app.dependency_overrides.clear()
