"""
Centralized OpenRouter (OpenAI SDK) Invocation & Free-Model Fallback Service.

Shared by lease extraction, AI assistant chat, and contract summary so all
AI workflows handle upstream provider degradation consistently while strictly
preserving the configured primary model and restricting fallbacks to `:free`
models only.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, List, Literal, Optional, Sequence, Tuple

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    RateLimitError,
)

logger = logging.getLogger(__name__)

DEFAULT_OPENROUTER_MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"
DEFAULT_FREE_FALLBACK_MODELS: Tuple[str, ...] = (
    "nvidia/nemotron-3.5-super-vl:free",
    "google/gemma-4-26b-a4b-it:free",
)
DEFAULT_TIMEOUT_SECONDS = 45.0


@dataclass
class OpenRouterCallResult:
    status: Literal["success", "error"]
    content: Optional[str] = None
    model_used: Optional[str] = None
    used_fallback: bool = False
    warning: Optional[str] = None
    error_type: Optional[str] = None
    error_message: Optional[str] = None


def get_primary_model() -> str:
    """Return the configured OpenRouter primary model ID."""
    return os.getenv("OPENROUTER_MODEL", DEFAULT_OPENROUTER_MODEL).strip() or DEFAULT_OPENROUTER_MODEL


def get_free_fallback_models(primary_model: str) -> List[str]:
    """
    Return deduplicated `:free` fallback model IDs excluding primary_model.
    Paid models (without `:free` suffix) are strictly excluded.
    """
    raw = os.getenv("OPENROUTER_FALLBACK_MODELS", "").strip()
    if raw:
        candidates = [item.strip() for item in raw.split(",") if item.strip()]
    else:
        candidates = list(DEFAULT_FREE_FALLBACK_MODELS)

    seen = {primary_model}
    result: List[str] = []
    for candidate in candidates:
        if candidate.endswith(":free") and candidate not in seen:
            seen.add(candidate)
            result.append(candidate)
    return result


def extract_safe_error_detail(exc: Exception) -> Tuple[Optional[int], str]:
    """Extract HTTP status code and safe error text without exposing secrets."""
    status_code = getattr(exc, "status_code", None)
    body = getattr(exc, "body", None)
    detail = ""
    if isinstance(body, dict):
        msg = body.get("message") or ""
        meta = body.get("metadata")
        raw_meta = meta.get("raw") if isinstance(meta, dict) else ""
        detail = f"{msg} {raw_meta}".strip()
    elif isinstance(body, str):
        detail = body
    if not detail:
        detail = str(exc)
    return status_code, detail[:300]


def is_provider_degraded_error(detail: str) -> bool:
    """Return True when an HTTP 400 error indicates upstream provider unavailability."""
    lower = detail.lower()
    return any(
        hint in lower
        for hint in (
            "degraded",
            "provider returned error",
            "temporarily unavailable",
            "overloaded",
            "no endpoints found",
        )
    )


def map_error_to_http_status(error_type: Optional[str]) -> int:
    """Map an OpenRouterCallResult error_type to an appropriate HTTP status code."""
    return {
        "timeout": 504,
        "rate_limit": 429,
        "invalid_json": 502,
        "invalid_response": 502,
        "api_error": 502,
        "bad_request": 400,
        "provider_unavailable": 503,
        "auth_error": 502,
        "empty_document": 422,
    }.get(error_type or "", 502)


def invoke_chat_completion(
    client: Any,
    messages: Sequence[dict],
    *,
    temperature: float = 0,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    model: Optional[str] = None,
    allow_fallback: Optional[bool] = None,
) -> OpenRouterCallResult:
    """
    Invoke OpenRouter chat.completions.create with centralized error classification
    and bounded `:free`-only fallback on upstream provider degradation.
    """
    selected_model = model or get_primary_model()
    use_fallback = (model is None) if allow_fallback is None else allow_fallback

    def _call(target_model: str) -> str:
        response = client.chat.completions.create(
            model=target_model,
            messages=list(messages),
            temperature=temperature,
            timeout=timeout,
        )
        choices = getattr(response, "choices", None) or []
        if not choices or getattr(choices[0], "message", None) is None:
            raise ValueError("Model returned no choices.")
        content = choices[0].message.content
        if content is None or not str(content).strip():
            raise ValueError("Model returned empty content.")
        return str(content)

    def _try_fallbacks() -> Optional[OpenRouterCallResult]:
        if not use_fallback:
            return None
        for fb_model in get_free_fallback_models(selected_model):
            try:
                content = _call(fb_model)
                logger.info("OpenRouter request succeeded via free fallback model=%s", fb_model)
                return OpenRouterCallResult(
                    status="success",
                    content=content,
                    model_used=fb_model,
                    used_fallback=True,
                    warning=(
                        f"Primary model '{selected_model}' was unavailable; "
                        f"completed using free fallback '{fb_model}'."
                    ),
                )
            except AuthenticationError as fb_auth:
                fb_status, _ = extract_safe_error_detail(fb_auth)
                logger.error("OpenRouter authentication failed during fallback (status=%s).", fb_status)
                return OpenRouterCallResult(
                    status="error",
                    error_type="auth_error",
                    error_message="AI service authentication failed. Please contact the administrator.",
                )
            except Exception as fb_exc:
                fb_status, _ = extract_safe_error_detail(fb_exc)
                logger.warning(
                    "OpenRouter fallback model %s failed (%s, status=%s).",
                    fb_model,
                    type(fb_exc).__name__,
                    fb_status,
                )
                continue
        return None

    try:
        content = _call(selected_model)
        return OpenRouterCallResult(
            status="success",
            content=content,
            model_used=selected_model,
            used_fallback=False,
        )

    except (APITimeoutError, TimeoutError):
        logger.warning("OpenRouter request timed out (model=%s).", selected_model)
        return OpenRouterCallResult(
            status="error",
            error_type="timeout",
            error_message="The AI request timed out. Please try again.",
        )

    except RateLimitError as exc:
        status_code, _ = extract_safe_error_detail(exc)
        logger.warning("OpenRouter rate limit hit (status=%s, model=%s).", status_code, selected_model)
        return OpenRouterCallResult(
            status="error",
            error_type="rate_limit",
            error_message="AI service rate limit exceeded. Please wait and try again.",
        )

    except AuthenticationError as exc:
        status_code, _ = extract_safe_error_detail(exc)
        logger.error("OpenRouter authentication failed (status=%s).", status_code)
        return OpenRouterCallResult(
            status="error",
            error_type="auth_error",
            error_message="AI service authentication failed. Please contact the administrator.",
        )

    except BadRequestError as exc:
        status_code, detail = extract_safe_error_detail(exc)
        logger.warning(
            "OpenRouter BadRequestError (status=%s, model=%s): %s",
            status_code,
            selected_model,
            detail,
        )
        if is_provider_degraded_error(detail):
            fb_res = _try_fallbacks()
            if fb_res is not None:
                return fb_res
            return OpenRouterCallResult(
                status="error",
                error_type="provider_unavailable",
                error_message="AI service is temporarily unavailable. Please try again shortly.",
            )
        return OpenRouterCallResult(
            status="error",
            error_type="bad_request",
            error_message="The AI request was rejected. Please try again later.",
        )

    except (APIConnectionError, APIStatusError) as exc:
        status_code, _ = extract_safe_error_detail(exc)
        logger.warning(
            "OpenRouter provider/connection error (%s, status=%s, model=%s).",
            type(exc).__name__,
            status_code,
            selected_model,
        )
        if isinstance(exc, APIStatusError) and status_code is not None and 400 <= status_code < 500:
            return OpenRouterCallResult(
                status="error",
                error_type="bad_request",
                error_message="The AI request was rejected. Please try again later.",
            )
        fb_res = _try_fallbacks()
        if fb_res is not None:
            return fb_res
        return OpenRouterCallResult(
            status="error",
            error_type="provider_unavailable",
            error_message="AI service is temporarily unavailable. Please try again shortly.",
        )

    except ValueError as exc:
        logger.warning("OpenRouter invalid response (%s): %s", selected_model, str(exc))
        return OpenRouterCallResult(
            status="error",
            error_type="invalid_response",
            error_message="The AI returned an empty or invalid response. Please try again.",
        )

    except Exception as exc:
        logger.warning("OpenRouter unexpected error (%s): %s", selected_model, type(exc).__name__)
        return OpenRouterCallResult(
            status="error",
            error_type="api_error",
            error_message="AI service is temporarily unavailable. Please try again shortly.",
        )
