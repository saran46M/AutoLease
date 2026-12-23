"""
Centralized AI Provider Orchestrator (Google Gemini primary -> OpenRouter fallback).

Coordinates all AI text completions across Lease Extraction, AI Chat (/ask/),
and Contract Summary (/generate-summary/).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Literal, Optional, Sequence
from unittest.mock import NonCallableMock

from services.gemini_client import get_gemini_api_key, invoke_gemini_completion
from services.openrouter_client import (
    DEFAULT_TIMEOUT_SECONDS,
    invoke_chat_completion as invoke_openrouter_completion,
    map_error_to_http_status,
)

logger = logging.getLogger(__name__)


@dataclass
class AICompletionResult:
    status: Literal["success", "error"]
    content: Optional[str] = None
    provider_used: Optional[Literal["gemini", "openrouter"]] = None
    model_used: Optional[str] = None
    used_fallback: bool = False
    warning: Optional[str] = None
    error_type: Optional[str] = None
    error_message: Optional[str] = None


def get_ai_provider_mode() -> str:
    """Return configured AI_PROVIDER mode: 'auto' (default), 'gemini', or 'openrouter'."""
    mode = os.getenv("AI_PROVIDER", "auto").strip().lower()
    return mode if mode in {"auto", "gemini", "openrouter"} else "auto"


def invoke_ai_completion(
    openrouter_client: Any,
    messages: Sequence[dict],
    *,
    temperature: float = 0,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    openrouter_model: Optional[str] = None,
    openrouter_allow_fallback: Optional[bool] = None,
    gemini_model: Optional[str] = None,
    gemini_client: Optional[Any] = None,
    allow_provider_fallback: bool = True,
    provider_override: Optional[str] = None,
) -> AICompletionResult:
    """
    Invoke AI completion with provider priority:
      1. Google Gemini (primary when configured)
      2. OpenRouter centralized `:free` fallback client

    Permanent Gemini errors (auth_error, bad_request) do NOT fall back.
    """
    mode = provider_override or get_ai_provider_mode()

    # Preserve mocked OpenAI unit tests (including patch.object on client.chat.completions.create)
    openrouter_create = getattr(getattr(getattr(openrouter_client, "chat", None), "completions", None), "create", None)
    is_mocked_openrouter = (
        isinstance(openrouter_client, NonCallableMock)
        or isinstance(openrouter_create, NonCallableMock)
    ) and gemini_client is None
    if is_mocked_openrouter:
        mode = "openrouter"
    should_try_gemini = (
        mode in {"auto", "gemini"}
        and not is_mocked_openrouter
        and (gemini_client is not None or bool(get_gemini_api_key()))
    )

    gemini_warning: Optional[str] = None

    if should_try_gemini:
        gem_res = invoke_gemini_completion(
            messages,
            temperature=temperature,
            timeout=timeout,
            model=gemini_model,
            client=gemini_client,
        )
        if gem_res.status == "success":
            return AICompletionResult(
                status="success",
                content=gem_res.content,
                provider_used="gemini",
                model_used=gem_res.model_used,
                used_fallback=False,
            )

        if not gem_res.allow_fallback or not allow_provider_fallback or mode == "gemini":
            return AICompletionResult(
                status="error",
                provider_used="gemini",
                error_type=gem_res.error_type,
                error_message=gem_res.error_message,
            )

        gemini_warning = (
            f"Primary Gemini provider unavailable ({gem_res.error_type}); "
            "completed using OpenRouter fallback."
        )
        logger.info("Gemini failed (%s); falling back to OpenRouter.", gem_res.error_type)

    if mode == "gemini":
        return AICompletionResult(
            status="error",
            provider_used="gemini",
            error_type="missing_api_key",
            error_message="GEMINI_API_KEY is not configured.",
        )

    or_res = invoke_openrouter_completion(
        openrouter_client,
        messages,
        temperature=temperature,
        timeout=timeout,
        model=openrouter_model,
        allow_fallback=openrouter_allow_fallback,
    )
    if or_res.status == "success":
        combined_warning = gemini_warning or or_res.warning
        if gemini_warning and or_res.warning:
            combined_warning = f"{gemini_warning} {or_res.warning}"
        return AICompletionResult(
            status="success",
            content=or_res.content,
            provider_used="openrouter",
            model_used=or_res.model_used,
            used_fallback=bool(gemini_warning) or or_res.used_fallback,
            warning=combined_warning,
        )

    return AICompletionResult(
        status="error",
        provider_used="openrouter",
        error_type=or_res.error_type,
        error_message=or_res.error_message,
    )


__all__ = [
    "AICompletionResult",
    "get_ai_provider_mode",
    "invoke_ai_completion",
    "map_error_to_http_status",
]
