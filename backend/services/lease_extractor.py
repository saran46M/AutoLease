"""
Modular AI Lease Data Extraction & Validation Service.

Uses the existing OpenRouter (OpenAI SDK) client to extract structured lease
fields from document text, strips Markdown JSON fences, normalizes values and
units, attaches source-page evidence when reliably located, validates every
field with Pydantic, and retries malformed responses a bounded number of times.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from models.lease_schema import (
    ALL_LEASE_FIELDS,
    FIELD_ALIASES,
    ExtractedField,
    FieldValidationStatus,
    LeaseExtractionResult,
    LeaseExtractionSchema,
)
from services.ai_provider import invoke_ai_completion
from services.openrouter_client import (
    DEFAULT_FREE_FALLBACK_MODELS,
    DEFAULT_OPENROUTER_MODEL,
    DEFAULT_TIMEOUT_SECONDS,
    get_free_fallback_models as _get_free_fallback_models,
    get_primary_model as _get_model_name,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_RETRIES = 2
MAX_EXTRACTION_INPUT_CHARS = 120_000

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_MISSING_SENTINELS = {"", "null", "none", "n/a", "na", "unknown", "not specified", "not found", "-"}
_AMBIGUOUS_HINTS = re.compile(
    r"\b(varies|variable|depending|approx|approximately|estimated|about|up to|between|tbd|subject to|or more|or less)\b",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9.])(-?\d{1,3}(?:,\d{3})+|-?\d+)(?:\.(\d+))?")
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)


def _sanitize_document_text(text: str) -> Tuple[str, Optional[str]]:
    """
    Remove NUL/control characters and invalid UTF-8 surrogates, and bound length
    so oversized OCR/PDF text never triggers an HTTP 400 context overflow.
    """
    cleaned = text.encode("utf-8", errors="ignore").decode("utf-8", errors="ignore")
    cleaned = _CONTROL_CHARS_RE.sub(" ", cleaned).strip()
    warning: Optional[str] = None
    if len(cleaned) > MAX_EXTRACTION_INPUT_CHARS:
        cleaned = cleaned[:MAX_EXTRACTION_INPUT_CHARS]
        warning = (
            f"Document text exceeded {MAX_EXTRACTION_INPUT_CHARS:,} characters and was truncated "
            "to fit model context limits."
        )
    return cleaned, warning


def _get_max_retries() -> int:
    raw = os.getenv("LEASE_EXTRACTION_MAX_RETRIES", str(DEFAULT_MAX_RETRIES)).strip()
    try:
        val = int(raw)
        return max(0, min(val, 5))
    except ValueError:
        return DEFAULT_MAX_RETRIES


def _get_timeout_seconds() -> float:
    raw = os.getenv("LEASE_EXTRACTION_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS)).strip()
    try:
        val = float(raw)
        return val if val > 0 else DEFAULT_TIMEOUT_SECONDS
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS


# ---------------------------------------------------------------------------
# Prompt Builder & Safe JSON Parsing
# ---------------------------------------------------------------------------

def build_extraction_prompt(document_text: str, source_label: str = "document") -> str:
    """Build a strict JSON-only extraction prompt covering all 25 lease fields."""
    fields_list = "\n".join(f"- {name}" for name in ALL_LEASE_FIELDS)
    return f"""Extract the following details from this car lease agreement {source_label}.
Return ONLY a single valid JSON object (no Markdown fences, no commentary).
Include every field listed below. Use null if a field is not present in the document.
Do NOT invent or guess values. Preserve units (e.g., "$450/month", "$0.25 per mile",
"12,000 miles/year", "36 months", "4.5%").

Fields:
{fields_list}

Document:
{document_text}
"""


def parse_llm_json(raw_output: str) -> Dict[str, Any]:
    """
    Safely parse JSON returned by an LLM.
    Handles Markdown ```json ... ``` code fences and leading/trailing chatter.
    Raises json.JSONDecodeError or ValueError if no valid JSON object is found.
    """
    if not isinstance(raw_output, str) or not raw_output.strip():
        raise ValueError("LLM returned empty response.")

    text = raw_output.strip()

    # 1. Strip Markdown code fence if present
    fence_match = _CODE_FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()

    # 2. Direct JSON parse attempt
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
        raise ValueError("Expected a JSON object from LLM.")
    except json.JSONDecodeError:
        pass

    # 3. Fallback: slice from first '{' to last '}'
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidate = text[start : end + 1]
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed
        raise ValueError("Expected a JSON object from LLM.")

    raise json.JSONDecodeError("No JSON object found in LLM output.", text, 0)


# ---------------------------------------------------------------------------
# Numeric & Unit Normalization
# ---------------------------------------------------------------------------

def _is_missing_raw(raw: Any) -> bool:
    if raw is None:
        return True
    if isinstance(raw, str) and raw.strip().lower() in _MISSING_SENTINELS:
        return True
    return False


def _to_clean_number(num: float) -> Any:
    """Return int if float represents a whole number, otherwise rounded float."""
    if float(num).is_integer():
        return int(num)
    return round(float(num), 4)


def _extract_single_number(raw: Any) -> Tuple[Optional[float], FieldValidationStatus, Optional[str]]:
    """
    Extract a single non-negative number from raw value.
    Returns (number_or_none, status, note).
    Distinguishes missing, explicit zero, invalid, and ambiguous values.
    """
    if _is_missing_raw(raw):
        return None, "missing", None

    if isinstance(raw, bool):
        return None, "invalid", "Boolean value is not a valid numeric lease term."

    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val) or val < 0:
            return None, "invalid", "Numeric value must be finite and non-negative."
        return val, "valid", None

    if isinstance(raw, str):
        text = raw.strip()
        if _AMBIGUOUS_HINTS.search(text):
            return None, "ambiguous", "Value contains ambiguous/variable phrasing."

        matches = _NUMBER_RE.findall(text)
        if not matches:
            return None, "invalid", "Could not parse a numeric value."
        if len(matches) > 1:
            return None, "ambiguous", "Multiple numeric values found; manual review needed."

        int_part, frac_part = matches[0]
        num_str = f"{int_part.replace(',', '')}.{frac_part}" if frac_part else int_part.replace(",", "")
        try:
            val = float(num_str)
        except ValueError:
            return None, "invalid", "Invalid number format."

        if not math.isfinite(val) or val < 0:
            return None, "invalid", "Negative or non-finite values are invalid."
        return val, "valid", None

    return None, "invalid", f"Unsupported value type: {type(raw).__name__}."


def _normalize_money_field(raw: Any, default_unit: str) -> ExtractedField:
    val, status, note = _extract_single_number(raw)
    if status != "valid" or val is None:
        return ExtractedField(value=None, raw_value=raw, status=status, notes=note)
    return ExtractedField(
        value=_to_clean_number(val),
        raw_value=raw,
        unit=default_unit,
        status="valid",
    )


def _normalize_percent_field(raw: Any) -> ExtractedField:
    val, status, note = _extract_single_number(raw)
    if status != "valid" or val is None:
        return ExtractedField(value=None, raw_value=raw, status=status, notes=note)
    if val > 100:
        return ExtractedField(
            value=None,
            raw_value=raw,
            status="invalid",
            notes="Interest rate cannot exceed 100%.",
        )
    return ExtractedField(
        value=_to_clean_number(val),
        raw_value=raw,
        unit="percent",
        status="valid",
    )


def _normalize_tenure_field(raw: Any) -> ExtractedField:
    val, status, note = _extract_single_number(raw)
    if status != "valid" or val is None:
        return ExtractedField(value=None, raw_value=raw, status=status, notes=note)
    if val == 0:
        return ExtractedField(
            value=None,
            raw_value=raw,
            status="invalid",
            notes="Lease tenure must be greater than 0 months.",
        )

    is_years = False
    if isinstance(raw, str):
        lower = raw.lower()
        if "year" in lower or re.search(r"\byrs?\b", lower):
            is_years = True

    months = val * 12 if is_years else val
    return ExtractedField(
        value=_to_clean_number(months),
        raw_value=raw,
        unit="months",
        status="valid",
    )


def _normalize_mileage_field(raw: Any) -> ExtractedField:
    """
    Normalize Allowed Mileage while preserving annual vs. total unit distinction.
    Never converts an explicit miles/year figure into total mileage or vice versa.
    """
    val, status, note = _extract_single_number(raw)
    if status != "valid" or val is None:
        return ExtractedField(value=None, raw_value=raw, status=status, notes=note)

    unit = "miles"
    if isinstance(raw, str):
        lower = raw.lower()
        if any(tok in lower for tok in ("/year", "/yr", "per year", "per yr", "annual", "annually", "a year")):
            unit = "miles/year"
        elif "total" in lower or "term" in lower or "lease" in lower:
            unit = "miles"

    return ExtractedField(
        value=_to_clean_number(val),
        raw_value=raw,
        unit=unit,
        status="valid",
    )


def _normalize_year_field(raw: Any) -> ExtractedField:
    val, status, note = _extract_single_number(raw)
    if status != "valid" or val is None:
        return ExtractedField(value=None, raw_value=raw, status=status, notes=note)
    year_int = int(round(val))
    if not (1980 <= year_int <= 2035):
        return ExtractedField(
            value=None,
            raw_value=raw,
            status="invalid",
            notes="Vehicle year outside plausible range (1980-2035).",
        )
    return ExtractedField(value=year_int, raw_value=raw, status="valid")


def _normalize_text_field(raw: Any) -> ExtractedField:
    if _is_missing_raw(raw):
        return ExtractedField(value=None, raw_value=raw, status="missing")
    if isinstance(raw, bool):
        return ExtractedField(value=None, raw_value=raw, status="invalid", notes="Boolean is invalid for text field.")
    if isinstance(raw, (list, dict)):
        cleaned = json.dumps(raw)
        return ExtractedField(value=cleaned, raw_value=raw, status="valid")
    text = str(raw).strip()
    if not text:
        return ExtractedField(value=None, raw_value=raw, status="missing")
    return ExtractedField(value=text, raw_value=raw, status="valid")


# ---------------------------------------------------------------------------
# Source Page & Evidence Linking
# ---------------------------------------------------------------------------

def _locate_evidence(
    raw_value: Any,
    pages: Sequence[Any],
    max_excerpt_len: int = 140,
) -> Tuple[Optional[int], Optional[str]]:
    """
    Find a short matching excerpt and 1-indexed page number from extracted pages.
    Returns (None, None) when no reliable match is found — never invents references.
    """
    if not pages or _is_missing_raw(raw_value):
        return None, None

    needle = str(raw_value).strip()
    if len(needle) < 2:
        return None, None

    # Build candidate needles: exact raw text first, then numeric token without commas/$
    candidates = [needle]
    num_match = _NUMBER_RE.search(needle)
    if num_match:
        tok = num_match.group(0)
        if tok not in candidates and len(tok) >= 2:
            candidates.append(tok)

    for page in pages:
        page_num = getattr(page, "page_number", None)
        page_text = getattr(page, "text", "") or ""
        if not isinstance(page_num, int) or not page_text:
            continue

        lower_text = page_text.lower()
        for cand in candidates:
            idx = lower_text.find(cand.lower())
            if idx != -1:
                half = max(20, (max_excerpt_len - len(cand)) // 2)
                start = max(0, idx - half)
                end = min(len(page_text), idx + len(cand) + half)
                excerpt = page_text[start:end].replace("\n", " ").strip()
                return page_num, excerpt

    return None, None


# ---------------------------------------------------------------------------
# Dict Normalization into LeaseExtractionSchema
# ---------------------------------------------------------------------------

def _canonicalize_keys(raw_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Map exact field names and known aliases to canonical names."""
    canonical: Dict[str, Any] = {}
    lower_lookup = {name.lower(): name for name in ALL_LEASE_FIELDS}

    for k, v in raw_dict.items():
        if not isinstance(k, str):
            continue
        key_clean = k.strip()
        key_lower = key_clean.lower()
        if key_lower in lower_lookup:
            canonical[lower_lookup[key_lower]] = v
        elif key_lower in FIELD_ALIASES:
            target = FIELD_ALIASES[key_lower]
            if target not in canonical:
                canonical[target] = v

    return canonical


def build_lease_schema(
    raw_dict: Dict[str, Any],
    pages: Optional[Sequence[Any]] = None,
) -> LeaseExtractionSchema:
    """Validate and normalize a raw LLM JSON dict into LeaseExtractionSchema."""
    data = _canonicalize_keys(raw_dict)
    page_list = list(pages) if pages else []

    def attach_evidence(field: ExtractedField) -> ExtractedField:
        if field.status == "valid" and page_list:
            page_no, excerpt = _locate_evidence(field.raw_value, page_list)
            field.source_page = page_no
            field.evidence = excerpt
        return field

    return LeaseExtractionSchema(
        agreement_number=attach_evidence(_normalize_text_field(data.get("Agreement Number"))),
        date_of_agreement=attach_evidence(_normalize_text_field(data.get("Date of Agreement"))),
        lessor_name=attach_evidence(_normalize_text_field(data.get("Lessor Name"))),
        lessor_contact=attach_evidence(_normalize_text_field(data.get("Lessor Contact"))),
        lessee_name=attach_evidence(_normalize_text_field(data.get("Lessee Name"))),
        lessee_contact=attach_evidence(_normalize_text_field(data.get("Lessee Contact"))),
        vehicle_brand=attach_evidence(_normalize_text_field(data.get("Vehicle Brand"))),
        vehicle_model=attach_evidence(_normalize_text_field(data.get("Vehicle Model"))),
        vehicle_year=attach_evidence(_normalize_year_field(data.get("Vehicle Year"))),
        vehicle_vin=attach_evidence(_normalize_text_field(data.get("Vehicle VIN"))),
        lease_amount=attach_evidence(_normalize_money_field(data.get("Lease Amount"), "USD")),
        down_payment=attach_evidence(_normalize_money_field(data.get("Down Payment"), "USD")),
        monthly_payment=attach_evidence(_normalize_money_field(data.get("Monthly Payment"), "USD/month")),
        interest_rate=attach_evidence(_normalize_percent_field(data.get("Interest Rate"))),
        tenure=attach_evidence(_normalize_tenure_field(data.get("Tenure"))),
        allowed_mileage=attach_evidence(_normalize_mileage_field(data.get("Allowed Mileage"))),
        excess_mileage_fee=attach_evidence(_normalize_money_field(data.get("Excess Mileage Fee"), "USD/mile")),
        acquisition_fee=attach_evidence(_normalize_money_field(data.get("Acquisition Fee"), "USD")),
        disposition_fee=attach_evidence(_normalize_money_field(data.get("Disposition Fee"), "USD")),
        residual_value=attach_evidence(_normalize_money_field(data.get("Residual Value"), "USD")),
        early_termination_fee=attach_evidence(_normalize_money_field(data.get("Early Termination Fee"), "USD")),
        insurance_requirement=attach_evidence(_normalize_text_field(data.get("Insurance Requirement"))),
        maintenance_responsibility=attach_evidence(_normalize_text_field(data.get("Maintenance Responsibility"))),
        signatures=attach_evidence(_normalize_text_field(data.get("Signatures"))),
        notes=attach_evidence(_normalize_text_field(data.get("Notes"))),
    )


# ---------------------------------------------------------------------------
# Main LLM Extraction Entrypoint
# ---------------------------------------------------------------------------

def extract_lease_data(
    client: Any,
    document_text: str,
    source_label: str = "document",
    pages: Optional[Sequence[Any]] = None,
    model: Optional[str] = None,
    max_retries: Optional[int] = None,
    timeout_seconds: Optional[float] = None,
    gemini_client: Optional[Any] = None,
) -> LeaseExtractionResult:
    """
    Call OpenRouter (via provided OpenAI SDK client) to extract, parse, normalize,
    and validate lease agreement fields with bounded retries.
    """
    if not document_text or not document_text.strip():
        return LeaseExtractionResult(
            status="error",
            attempts=0,
            error_type="empty_document",
            error_message="Cannot extract lease data from empty document text.",
        )

    selected_model = model or _get_model_name()
    retries = _get_max_retries() if max_retries is None else max(0, max_retries)
    timeout = timeout_seconds if timeout_seconds is not None else _get_timeout_seconds()
    max_attempts = retries + 1

    sanitized_text, truncation_warning = _sanitize_document_text(document_text)
    if not sanitized_text:
        return LeaseExtractionResult(
            status="error",
            attempts=0,
            error_type="empty_document",
            error_message="Unable to extract readable lease information. Please upload a clearer document.",
        )

    prompt = build_extraction_prompt(sanitized_text, source_label=source_label)
    messages = [
        {
            "role": "system",
            "content": (
                "You are a legal document extraction assistant. "
                "Return ONLY a single valid JSON object with no surrounding text."
            ),
        },
        {"role": "user", "content": prompt},
    ]
    last_raw_output: Optional[str] = None
    warnings: List[str] = []
    if truncation_warning:
        warnings.append(truncation_warning)

    active_model = selected_model
    allow_fallback = model is None
    active_provider = None

    for attempt in range(1, max_attempts + 1):
        if active_provider == "openrouter":
            ai_res = invoke_ai_completion(
                client,
                messages,
                temperature=0,
                timeout=timeout,
                openrouter_model=active_model if not allow_fallback else None,
                openrouter_allow_fallback=allow_fallback,
                provider_override="openrouter",
            )
        else:
            ai_res = invoke_ai_completion(
                client,
                messages,
                temperature=0,
                timeout=timeout,
                openrouter_model=active_model if not allow_fallback else None,
                openrouter_allow_fallback=allow_fallback,
                gemini_client=gemini_client,
            )

        if ai_res.status != "success":
            return LeaseExtractionResult(
                status="error",
                attempts=attempt,
                warnings=warnings,
                error_type=ai_res.error_type or "api_error",
                error_message=ai_res.error_message or "AI service is temporarily unavailable. Please try again shortly.",
            )

        if ai_res.used_fallback and ai_res.warning and ai_res.warning not in warnings:
            warnings.append(ai_res.warning)
        if ai_res.provider_used == "openrouter" and ai_res.model_used:
            active_provider = "openrouter"
            active_model = ai_res.model_used
            allow_fallback = False

        raw_output = ai_res.content or ""
        last_raw_output = raw_output

        try:
            parsed = parse_llm_json(raw_output)
            lease_schema = build_lease_schema(parsed, pages=pages)
            flat_data = lease_schema.to_flat_dict()
            risk_data = lease_schema.to_risk_scorer_dict()

            # Surface field-level validation warnings
            for field_name, field_obj in lease_schema._field_map().items():
                if field_obj.status in {"invalid", "ambiguous"}:
                    warnings.append(f"{field_name}: {field_obj.status} ({field_obj.notes or 'check value'})")

            return LeaseExtractionResult(
                status="success",
                lease=lease_schema,
                data=flat_data,
                risk_data=risk_data,
                attempts=attempt,
                warnings=warnings,
            )

        except (json.JSONDecodeError, ValueError) as exc:
            warnings.append(f"Attempt {attempt} returned malformed JSON ({type(exc).__name__}).")
            logger.warning("Malformed JSON from LLM on attempt %d/%d.", attempt, max_attempts)
            if attempt >= max_attempts:
                return LeaseExtractionResult(
                    status="error",
                    attempts=attempt,
                    warnings=warnings,
                    error_type="invalid_json",
                    error_message="Could not parse AI response as JSON",
                    raw_output=last_raw_output,
                )

    return LeaseExtractionResult(
        status="error",
        attempts=max_attempts,
        warnings=warnings,
        error_type="invalid_json",
        error_message="Could not parse AI response as JSON",
        raw_output=last_raw_output,
    )
