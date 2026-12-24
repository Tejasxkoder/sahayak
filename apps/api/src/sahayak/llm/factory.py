"""Builds the fallback chain from settings."""

from __future__ import annotations

import httpx

from sahayak.core.config import Settings
from sahayak.llm.mock import MockProvider
from sahayak.llm.openai_compat import GEMINI_UNSIGNED, OpenAICompatProvider
from sahayak.llm.router import FallbackLLM

OPENROUTER_URL = "https://openrouter.ai/api/v1"
GROQ_URL = "https://api.groq.com/openai/v1"
GOOGLE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"

# OpenRouter shows these in its dashboards. They are optional and carry no secret.
OPENROUTER_HEADERS = {
    "HTTP-Referer": "https://github.com/Tejasxkoder/sahayak",
    "X-Title": "Sahayak",
}


def build_llm(settings: Settings, http: httpx.AsyncClient) -> FallbackLLM:
    providers: list[MockProvider | OpenAICompatProvider] = []
    missing: list[str] = []
    for name in settings.llm_providers:
        if name == "mock":
            providers.append(MockProvider())
            continue
        key = getattr(settings, f"{name}_api_key")
        if key is None:
            missing.append(name)
            continue
        common = {
            "name": name,
            "api_key": key.get_secret_value(),
            "model": getattr(settings, f"{name}_model"),
            "http": http,
            "timeout": settings.llm_timeout_seconds,
        }
        if name == "openrouter":
            providers.append(
                OpenAICompatProvider(base_url=OPENROUTER_URL, headers=OPENROUTER_HEADERS, **common)
            )
        elif name == "groq":
            providers.append(OpenAICompatProvider(base_url=GROQ_URL, **common))
        else:  # google
            providers.append(
                OpenAICompatProvider(
                    base_url=GOOGLE_URL,
                    echo_tool_call_extra=True,
                    unsigned_tool_call_extra=GEMINI_UNSIGNED,
                    **common,
                )
            )
    return FallbackLLM(
        providers, cooldown_seconds=settings.llm_cooldown_seconds, not_configured=missing
    )
