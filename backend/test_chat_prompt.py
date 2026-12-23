"""
Automated pytest suite for AI Assistant (/ask/) conversational question interpretation
and contextual answering across Gemini primary and OpenRouter fallback.

All unit tests use mocked provider responses.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from google.genai import errors as genai_errors

import main as app_main


def _setup_doc(monkeypatch, text: str | None = None, structured: dict | None = None):
    fake_user = SimpleNamespace(id=uuid.uuid4(), email="qa@example.com", name="QA")
    fake_doc = SimpleNamespace(
        id=uuid.uuid4(),
        file_type="pdf",
        filename="sample_lease.pdf",
        extraction=SimpleNamespace(
            structured_data=structured
            if structured is not None
            else {
                "Vehicle Brand": "Honda",
                "Vehicle Model": "Civic",
                "Vehicle Year": 2025,
                "Monthly Payment": "$389/month",
                "Tenure": "36 months",
                "Allowed Mileage": "12,000 miles/year",
                "Excess Mileage Fee": "$0.20 per mile",
                "Early Termination Fee": "$450",
                "Down Payment": "$2,500",
            },
            extracted_text=text
            if text is not None
            else (
                "CAR LEASE AGREEMENT\n"
                "Vehicle: 2025 Honda Civic\n"
                "Monthly Payment: $389/month for 36 months\n"
                "Down Payment: $2,500\n"
                "Allowed Mileage: 12,000 miles/year; Excess Mileage Fee: $0.20/mile\n"
                "Early Termination Fee: $450\n"
            ),
        ),
    )
    app_main.app.dependency_overrides[app_main.require_authenticated_user] = lambda: fake_user
    app_main.app.dependency_overrides[app_main.get_db] = lambda: MagicMock()
    monkeypatch.setattr(app_main, "_resolve_document", lambda db, doc_id, uid: (fake_doc, None))
    return fake_doc


@pytest.mark.parametrize(
    "question",
    [
        "can i consider this car",
        "Is this a good deal?",
        "Should I sign this lease?",
        "What are the risks?",
        "Explain the mileage charges.",
        "asdfghjkl???",
    ],
)
def test_build_chat_prompt_includes_context_and_natural_question_guidance(question):
    prompt = app_main.build_chat_prompt(
        question=question,
        document_label="PDF document",
        document_name="lease.pdf",
        structured_data={"Monthly Payment": "$389/month"},
        extracted_text="Monthly Payment: $389/month for 36 months.",
    )
    assert question in prompt
    assert "$389/month" in prompt
    assert "Never reject a question as incomplete" in prompt
    assert "Positive factors" in prompt
    assert "Information still needed" in prompt


def test_ask_short_question_with_gemini_mock_and_insufficient_doc_context(monkeypatch):
    fake_doc = _setup_doc(
        monkeypatch,
        text="Vehicle: 2025 Honda Civic. Monthly Payment: $389/month.",
        structured={"Vehicle Brand": "Honda", "Monthly Payment": "$389/month"},
    )
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AI_PROVIDER", "auto")

    captured_prompts = []

    def fake_generate_content(**kwargs):
        captured_prompts.append(kwargs.get("contents", ""))
        return SimpleNamespace(
            text=(
                "**Can you consider this car?**\n\n"
                "**Positive factors**\n- Monthly payment is $389/month for a 2025 Honda.\n\n"
                "**Information still needed**\n- Mileage allowance, fees, and vehicle condition are not in the document."
            )
        )

    fake_gem = MagicMock()
    fake_gem.models.generate_content.side_effect = fake_generate_content
    monkeypatch.setattr("services.gemini_client.create_gemini_client", lambda **kw: fake_gem)
    monkeypatch.setattr(app_main, "client", object())

    try:
        tc = TestClient(app_main.app)
        resp = tc.post(f"/ask/?document_id={fake_doc.id}", json="can i consider this car")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "success"
        assert body["document_id"] == str(fake_doc.id)
        assert "Positive factors" in body["answer"]
        assert "Information still needed" in body["answer"]
        assert "can i consider this car" in captured_prompts[0]
    finally:
        app_main.app.dependency_overrides.clear()


def test_ask_contextual_answer_falls_back_to_openrouter_mock(monkeypatch):
    fake_doc = _setup_doc(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AI_PROVIDER", "auto")

    gem_err = genai_errors.APIError(
        code=503,
        response_json={"error": {"code": 503, "status": "UNAVAILABLE", "message": "Unavailable"}},
        response=None,
    )
    fake_gem = MagicMock()
    fake_gem.models.generate_content.side_effect = gem_err
    monkeypatch.setattr("services.gemini_client.create_gemini_client", lambda **kw: fake_gem)

    class OpenRouterWrapper:
        def __init__(self):
            self.calls = 0
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        def _create(self, **kw):
            self.calls += 1
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="**Is this a good deal?**\n- $389/month with 12,000 miles/year."
                        )
                    )
                ]
            )

    or_wrapper = OpenRouterWrapper()
    monkeypatch.setattr(app_main, "client", or_wrapper)

    try:
        tc = TestClient(app_main.app)
        resp = tc.post(f"/ask/?document_id={fake_doc.id}", json="Is this a good deal?")
        assert resp.status_code == 200
        assert resp.json()["status"] == "success"
        assert "$389/month" in resp.json()["answer"]
        assert or_wrapper.calls == 1
    finally:
        app_main.app.dependency_overrides.clear()
