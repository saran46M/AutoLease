"""
Automated pytest suite for AI lease data extraction & validation (Stage 1, Task 3).

All LLM calls are mocked — zero paid API calls are made.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from openai import APITimeoutError, AuthenticationError, BadRequestError, RateLimitError

from models.lease_schema import LEGACY_LEASE_FIELDS, LeaseExtractionSchema
from risk_scorer import LeaseRiskScorer
from services.document_extractor import PageExtraction
from services.lease_extractor import (
    build_lease_schema,
    extract_lease_data,
    parse_llm_json,
)


def _mock_client(outputs: list[object]) -> MagicMock:
    """Create a mock OpenAI client whose create() yields responses or raises exceptions."""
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


def _sample_full_json() -> dict:
    return {
        "Agreement Number": "CLA-2026-8812",
        "Date of Agreement": "2026-01-15",
        "Lessor Name": "PrimeDrive Auto Leasing LLC",
        "Lessor Contact": "support@primedrive.example",
        "Lessee Name": "Alex Morgan",
        "Lessee Contact": "alex@example.com",
        "Vehicle Brand": "Toyota",
        "Vehicle Model": "Camry",
        "Vehicle Year": "2026",
        "Vehicle VIN": "4T1G11AK5PU123456",
        "Lease Amount": "$32,000",
        "Down Payment": "$3,000",
        "Monthly Payment": "$450/month",
        "Interest Rate": "4.5%",
        "Tenure": "3 years",
        "Allowed Mileage": "12,000 miles/year",
        "Excess Mileage Fee": "$0.25 per mile",
        "Acquisition Fee": "$695",
        "Disposition Fee": "$395",
        "Residual Value": "$18,500",
        "Early Termination Fee": "$4,500",
        "Insurance Requirement": "Full coverage required",
        "Maintenance Responsibility": "Lessee",
        "Signatures": "Signed by both parties",
        "Notes": "Includes GAP coverage",
    }


def test_valid_structured_json_extraction():
    payload = _sample_full_json()
    client = _mock_client([json.dumps(payload)])
    result = extract_lease_data(client, "Sample lease contract text")

    assert result.status == "success"
    assert result.attempts == 1
    assert isinstance(result.lease, LeaseExtractionSchema)
    assert result.data is not None

    # All 20 legacy field names preserved in flat response dict
    for key in LEGACY_LEASE_FIELDS:
        assert key in result.data

    assert result.lease.monthly_payment.value == 450
    assert result.lease.monthly_payment.unit == "USD/month"
    assert result.lease.monthly_payment.status == "valid"

    assert result.lease.excess_mileage_fee.value == 0.25
    assert result.lease.excess_mileage_fee.unit == "USD/mile"

    assert result.lease.tenure.value == 36
    assert result.lease.tenure.unit == "months"

    assert result.lease.interest_rate.value == 4.5
    assert result.lease.interest_rate.unit == "percent"

    assert result.lease.allowed_mileage.value == 12000
    assert result.lease.allowed_mileage.unit == "miles/year"

    assert result.lease.vehicle_year.value == 2026
    assert result.lease.down_payment.value == 3000
    assert result.lease.acquisition_fee.value == 695
    assert result.lease.disposition_fee.value == 395
    assert result.lease.residual_value.value == 18500


def test_json_with_markdown_code_fences():
    fenced = "Sure! Here is the extracted data:\n```json\n" + json.dumps(_sample_full_json()) + "\n```"
    parsed = parse_llm_json(fenced)
    assert parsed["Agreement Number"] == "CLA-2026-8812"

    client = _mock_client([fenced])
    result = extract_lease_data(client, "Sample text")
    assert result.status == "success"
    assert result.attempts == 1


def test_missing_fields_marked_missing_not_invented():
    client = _mock_client([json.dumps({"Agreement Number": "CLA-1", "Monthly Payment": None})])
    result = extract_lease_data(client, "Minimal lease text")

    assert result.status == "success"
    assert result.lease.agreement_number.status == "valid"
    assert result.lease.monthly_payment.status == "missing"
    assert result.lease.monthly_payment.value is None
    assert result.lease.early_termination_fee.status == "missing"
    assert result.data["Monthly Payment"] is None
    assert result.data["Early Termination Fee"] is None


def test_invalid_and_ambiguous_data_types_handled():
    raw = {
        "Monthly Payment": -450,
        "Interest Rate": 150,          # > 100% invalid
        "Vehicle Year": "1800",        # out of plausible range
        "Early Termination Fee": True, # bool invalid
        "Excess Mileage Fee": "varies between $0.20 and $0.35",  # ambiguous
    }
    schema = build_lease_schema(raw)
    assert schema.monthly_payment.status == "invalid"
    assert schema.interest_rate.status == "invalid"
    assert schema.vehicle_year.status == "invalid"
    assert schema.early_termination_fee.status == "invalid"
    assert schema.excess_mileage_fee.status == "ambiguous"


def test_explicit_zero_values_preserved_as_valid():
    raw = {
        "Down Payment": "$0",
        "Early Termination Fee": 0,
        "Excess Mileage Fee": "$0/mile",
        "Interest Rate": "0%",
        "Monthly Payment": "$0/month",
        "Allowed Mileage": "0 miles",
    }
    schema = build_lease_schema(raw)
    assert schema.down_payment.status == "valid" and schema.down_payment.value == 0
    assert schema.early_termination_fee.status == "valid" and schema.early_termination_fee.value == 0
    assert schema.excess_mileage_fee.status == "valid" and schema.excess_mileage_fee.value == 0
    assert schema.interest_rate.status == "valid" and schema.interest_rate.value == 0
    assert schema.monthly_payment.status == "valid" and schema.monthly_payment.value == 0
    assert schema.allowed_mileage.status == "valid" and schema.allowed_mileage.value == 0


@pytest.mark.parametrize(
    "raw_input,expected_val,expected_unit",
    [
        ("$450/month", 450, "USD/month"),
        ("$1,250.50 per month", 1250.5, "USD/month"),
    ],
)
def test_numeric_units_monthly_payment(raw_input, expected_val, expected_unit):
    schema = build_lease_schema({"Monthly Payment": raw_input})
    assert schema.monthly_payment.status == "valid"
    assert schema.monthly_payment.value == expected_val
    assert schema.monthly_payment.unit == expected_unit


def test_tenure_normalizes_years_and_months():
    s_years = build_lease_schema({"Tenure": "3 years"})
    s_months = build_lease_schema({"Tenure": "36 months"})
    assert s_years.tenure.value == 36 and s_years.tenure.unit == "months"
    assert s_months.tenure.value == 36 and s_months.tenure.unit == "months"


def test_malformed_json_retries_then_succeeds():
    valid_json = json.dumps({"Agreement Number": "CLA-RETRY-1", "Monthly Payment": "$400/month"})
    client = _mock_client(["not valid json at all", "{broken", valid_json])

    result = extract_lease_data(client, "Sample text", max_retries=2)
    assert result.status == "success"
    assert result.attempts == 3
    assert result.data["Agreement Number"] == "CLA-RETRY-1"
    assert len(result.warnings) == 2


def test_malformed_json_stops_after_max_retries():
    client = _mock_client(["bad1", "bad2", "bad3"])
    result = extract_lease_data(client, "Sample text", max_retries=2)

    assert result.status == "error"
    assert result.error_type == "invalid_json"
    assert result.attempts == 3
    assert client.chat.completions.create.call_count == 3


def test_api_timeout_handled():
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    client = _mock_client([APITimeoutError(request=req)])
    result = extract_lease_data(client, "Sample text", max_retries=2)

    assert result.status == "error"
    assert result.error_type == "timeout"
    assert result.attempts == 1


def test_rate_limit_handled():
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    resp = httpx.Response(429, request=req)
    client = _mock_client([RateLimitError("Rate limit exceeded", response=resp, body=None)])
    result = extract_lease_data(client, "Sample text", max_retries=2)

    assert result.status == "error"
    assert result.error_type == "rate_limit"
    assert result.attempts == 1


def test_mileage_unit_interpretation_prevents_double_annualization():
    # 12,000 miles/year over 36 months MUST become 12,000 mi/year in risk scorer (NOT 4,000!)
    raw_annual = {
        "Allowed Mileage": "12,000 miles/year",
        "Tenure": "36 months",
        "Monthly Payment": "$450/month",
        "Early Termination Fee": "$5,000",
        "Excess Mileage Fee": "$0.25 per mile",
        "Interest Rate": "4.5%",
    }
    schema_annual = build_lease_schema(raw_annual)
    assert schema_annual.allowed_mileage.value == 12000
    assert schema_annual.allowed_mileage.unit == "miles/year"

    risk_result = LeaseRiskScorer.calculate_lease_risk(schema_annual.to_risk_scorer_dict())
    assert risk_result["breakdown"]["Allowed Mileage"]["value"] == "12,000 mi/year"
    assert risk_result["risk_level"] == "Medium"

    # 36,000 total miles over 36 months ALSO becomes 12,000 mi/year in risk scorer
    raw_total = {**raw_annual, "Allowed Mileage": "36,000 total miles"}
    schema_total = build_lease_schema(raw_total)
    assert schema_total.allowed_mileage.value == 36000
    assert schema_total.allowed_mileage.unit == "miles"

    risk_result_total = LeaseRiskScorer.calculate_lease_risk(schema_total.to_risk_scorer_dict())
    assert risk_result_total["breakdown"]["Allowed Mileage"]["value"] == "12,000 mi/year"


def test_source_page_references_and_evidence_attached_only_when_found():
    pages = [
        PageExtraction(
            page_number=1,
            text="Agreement Number: CLA-2026-8812. Lessor: PrimeDrive Auto Leasing LLC.",
            method="pymupdf",
            char_count=72,
        ),
        PageExtraction(
            page_number=2,
            text="Financial Terms: Monthly Payment is $450/month. Early Termination Fee is $4,500.",
            method="pymupdf",
            char_count=80,
        ),
    ]
    raw = {
        "Agreement Number": "CLA-2026-8812",
        "Monthly Payment": "$450/month",
        "Residual Value": "$99,999",  # Not present in pages -> page must be None
    }
    schema = build_lease_schema(raw, pages=pages)
    assert schema.agreement_number.source_page == 1
    assert "CLA-2026-8812" in (schema.agreement_number.evidence or "")
    assert schema.monthly_payment.source_page == 2
    assert "$450/month" in (schema.monthly_payment.evidence or "")
    assert schema.residual_value.source_page is None
    assert schema.residual_value.evidence is None


def test_bad_request_degraded_provider_uses_free_fallback_and_succeeds():
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    resp = httpx.Response(400, request=req)
    degraded_err = BadRequestError(
        "Provider returned error",
        response=resp,
        body={
            "message": "Provider returned error",
            "code": 400,
            "metadata": {"raw": '{"status":400,"detail":"DEGRADED function cannot be invoked"}'},
        },
    )
    payload = _sample_full_json()
    client = _mock_client([degraded_err, json.dumps(payload)])
    result = extract_lease_data(client, "Sample lease contract text")

    assert result.status == "success"
    assert result.data is not None
    assert result.data["Monthly Payment"] == "$450/month"
    assert any("free fallback" in w.lower() for w in result.warnings)
    # Second call must use a :free fallback model
    second_call_model = client.chat.completions.create.call_args_list[1].kwargs["model"]
    assert second_call_model.endswith(":free")


def test_bad_request_non_provider_error_returns_safe_message():
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    resp = httpx.Response(400, request=req)
    err = BadRequestError("Invalid parameter", response=resp, body={"message": "Invalid parameter"})
    client = _mock_client([err])
    result = extract_lease_data(client, "Sample lease text")

    assert result.status == "error"
    assert result.error_type == "bad_request"
    assert "BadRequestError" not in (result.error_message or "")
    assert "rejected" in (result.error_message or "").lower()


def test_fallback_never_uses_non_free_models(monkeypatch):
    monkeypatch.setenv("OPENROUTER_FALLBACK_MODELS", "openai/gpt-4o,anthropic/claude-3.5-sonnet")
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    resp = httpx.Response(400, request=req)
    degraded_err = BadRequestError(
        "Provider returned error",
        response=resp,
        body={"message": "Provider returned error", "metadata": {"raw": "DEGRADED"}},
    )
    client = _mock_client([degraded_err])
    result = extract_lease_data(client, "Sample lease text")

    assert result.status == "error"
    assert result.error_type == "provider_unavailable"
    assert client.chat.completions.create.call_count == 1


def test_authentication_error_handled_safely():
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    resp = httpx.Response(401, request=req)
    client = _mock_client([AuthenticationError("Unauthorized", response=resp, body=None)])
    result = extract_lease_data(client, "Sample lease text")

    assert result.status == "error"
    assert result.error_type == "auth_error"
    assert "authentication" in (result.error_message or "").lower()


def test_large_and_control_char_text_sanitized_and_bounded():
    huge_text = "Monthly Payment: $450/month\x00\x07\n" + ("A" * 130_000)
    client = _mock_client([json.dumps({"Monthly Payment": "$450/month"})])
    result = extract_lease_data(client, huge_text)

    assert result.status == "success"
    assert any("truncated" in w.lower() for w in result.warnings)
    sent_prompt = client.chat.completions.create.call_args.kwargs["messages"][1]["content"]
    assert "\x00" not in sent_prompt
    assert len(sent_prompt) < 125_000
