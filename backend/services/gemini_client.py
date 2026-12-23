"""
Google Gemini Provider Integration using the official `google-genai` SDK.

Reads `GEMINI_API_KEY` and `GEMINI_MODEL` from environment variables, converts
chat messages into Gemini `system_instruction` + `contents`, classifies errors
safely, and never logs credentials or sensitive document contents.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Literal, Optional, Sequence

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types

logger = logging.getLogger(__name__)

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GEMINI_TIMEOUT_SECONDS = 45.0


@dataclass
class GeminiCallResult:
    status: Literal["success", "error"]
    content: Optional[str] = None
    model_used: Optional[str] = None
    error_type: Optional[str] = None
    error_message: Optional[str] = None
    allow_fallback: bool = False


def get_gemini_api_key() -> str:
    """Return configured GEMINI_API_KEY or empty string."""
    return os.getenv("GEMINI_API_KEY", "").strip()


def get_gemini_model() -> str:
    """Return configured GEMINI_MODEL or the default model ID."""
    return os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL


def create_gemini_client(
    api_key: Optional[str] = None,
    timeout_seconds: float = DEFAULT_GEMINI_TIMEOUT_SECONDS,
) -> genai.Client:
    """Initialize a `google.genai.Client` using the explicit api_key without mutating os.environ."""
    key = (api_key if api_key is not None else get_gemini_api_key()).strip()
    if not key:
        raise ValueError("GEMINI_API_KEY is not configured.")
    timeout_ms = max(1000, int(timeout_seconds * 1000))
    return genai.Client(
        api_key=key,
        http_options=genai_types.HttpOptions(timeout=timeout_ms),
    )


def _split_messages(messages: Sequence[dict]) -> tuple[Optional[str], str]:
    """Extract optional system instruction and user prompt text from chat messages."""
    system_parts: list[str] = []
    user_parts: list[str] = []
    for msg in messages:
        role = str(msg.get("role", "user")).lower()
        content = str(msg.get("content", "") or "").strip()
        if not content:
            continue
        if role == "system":
            system_parts.append(content)
        else:
            user_parts.append(content)
    system_instruction = "\n\n".join(system_parts) if system_parts else None
    user_content = "\n\n".join(user_parts)
    return system_instruction, user_content


def _classify_gemini_api_error(exc: Exception) -> tuple[str, str, bool]:
    """
    Map a google-genai APIError or transport exception to:
    (error_type, safe_user_message, allow_fallback).
    """
    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    status_str = str(getattr(exc, "status", "") or "").upper()
    msg_lower = str(exc).lower()

    # Authentication / Invalid key — never mask by silently falling back
    if (
        status_code in (401, 403)
        or "api_key_invalid" in msg_lower
        or "api key not valid" in msg_lower
        or "permission_denied" in status_str
        or "unauthenticated" in status_str
    ):
        return (
            "auth_error",
            "Gemini API authentication failed. Please verify GEMINI_API_KEY.",
            False,
        )

    # Quota / Rate limit — allow fallback to OpenRouter
    if status_code == 429 or "resource_exhausted" in status_str or "quota" in msg_lower:
        if "quota" in msg_lower:
            return (
                "quota_exceeded",
                "Gemini API quota exceeded. Please try again later.",
                True,
            )
        return (
            "rate_limit",
            "Gemini API rate limit exceeded. Please wait and try again.",
            True,
        )

    # Model not found / unavailable — allow fallback
    if status_code == 404 or "not_found" in status_str or "model" in msg_lower and "not found" in msg_lower:
        return (
            "model_unavailable",
            "Configured Gemini model is unavailable.",
            True,
        )

    # Client-side malformed request (400 excluding API_KEY_INVALID) — do not fallback
    if status_code == 400 or "invalid_argument" in status_str:
        return (
            "bad_request",
            "The AI request was rejected. Please check the document or question and try again.",
            False,
        )

    # Server / service unavailable (5xx) — allow fallback
    if (isinstance(status_code, int) and status_code >= 500) or "unavailable" in status_str:
        return (
            "provider_unavailable",
            "Gemini AI service is temporarily unavailable. Please try again shortly.",
            True,
        )

    return (
        "provider_unavailable",
        "Gemini AI service is temporarily unavailable. Please try again shortly.",
        True,
    )


def invoke_gemini_completion(
    messages: Sequence[dict],
    *,
    temperature: float = 0,
    timeout: float = DEFAULT_GEMINI_TIMEOUT_SECONDS,
    model: Optional[str] = None,
    client: Optional[Any] = None,
) -> GeminiCallResult:
    """
    Execute a text completion using Google Gemini (`google-genai`).
    Returns GeminiCallResult with safe error classification.
    """
    selected_model = model or get_gemini_model()

    if client is None:
        api_key = get_gemini_api_key()
        if not api_key:
            return GeminiCallResult(
                status="error",
                error_type="missing_api_key",
                error_message="GEMINI_API_KEY is not configured.",
                allow_fallback=True,
            )
        try:
            client = create_gemini_client(api_key=api_key, timeout_seconds=timeout)
        except Exception as exc:
            logger.warning("Failed to initialize Gemini client: %s", type(exc).__name__)
            return GeminiCallResult(
                status="error",
                error_type="network_error",
                error_message="Unable to initialize Gemini AI client.",
                allow_fallback=True,
            )

    system_instruction, user_content = _split_messages(messages)
    if not user_content:
        return GeminiCallResult(
            status="error",
            error_type="bad_request",
            error_message="Prompt content cannot be empty.",
            allow_fallback=False,
        )

    config = genai_types.GenerateContentConfig(
        temperature=temperature,
        system_instruction=system_instruction,
    )

    try:
        response = client.models.generate_content(
            model=selected_model,
            contents=user_content,
            config=config,
        )
        text = getattr(response, "text", None)
        if text is None or not str(text).strip():
            logger.warning("Gemini returned empty response (model=%s).", selected_model)
            return GeminiCallResult(
                status="error",
                error_type="invalid_response",
                error_message="Gemini returned an empty response.",
                allow_fallback=True,
            )
        return GeminiCallResult(
            status="success",
            content=str(text),
            model_used=selected_model,
        )

    except TimeoutError:
        logger.warning("Gemini request timed out (model=%s).", selected_model)
        return GeminiCallResult(
            status="error",
            error_type="timeout",
            error_message="The Gemini AI request timed out. Please try again.",
            allow_fallback=True,
        )

    except genai_errors.APIError as exc:
        err_type, err_msg, allow_fb = _classify_gemini_api_error(exc)
        logger.warning(
            "Gemini APIError (provider=gemini, model=%s, key_configured=%s, http_status=%s, google_status=%s, category=%s).",
            selected_model,
            bool(get_gemini_api_key()),
            getattr(exc, "code", None),
            getattr(exc, "status", None),
            err_type,
        )
        return GeminiCallResult(
            status="error",
            error_type=err_type,
            error_message=err_msg,
            allow_fallback=allow_fb,
        )

    except OSError as exc:
        logger.warning("Gemini network/connection error (%s, model=%s).", type(exc).__name__, selected_model)
        return GeminiCallResult(
            status="error",
            error_type="network_error",
            error_message="Network error while contacting Gemini AI.",
            allow_fallback=True,
        )

    except Exception as exc:
        err_type, err_msg, allow_fb = _classify_gemini_api_error(exc)
        logger.warning("Gemini unexpected error (%s -> %s, model=%s).", type(exc).__name__, err_type, selected_model)
        return GeminiCallResult(
            status="error",
            error_type=err_type,
            error_message=err_msg,
            allow_fallback=allow_fb,
        )
