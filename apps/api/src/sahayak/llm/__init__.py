"""Talking to AI models: OpenRouter first, Groq and Google as fallbacks, a mock for tests."""

from sahayak.llm.base import LLMProvider, complete
from sahayak.llm.errors import LLMUnavailable, ProviderError
from sahayak.llm.factory import build_llm
from sahayak.llm.mock import MockProvider
from sahayak.llm.router import FallbackLLM, ProviderCheck
from sahayak.llm.types import (
    ChatMessage,
    Completion,
    GenerationOptions,
    StreamReset,
    TextDelta,
    ToolCall,
    ToolSpec,
    Usage,
)

__all__ = [
    "ChatMessage",
    "Completion",
    "FallbackLLM",
    "GenerationOptions",
    "LLMProvider",
    "LLMUnavailable",
    "MockProvider",
    "ProviderCheck",
    "ProviderError",
    "StreamReset",
    "TextDelta",
    "ToolCall",
    "ToolSpec",
    "Usage",
    "build_llm",
    "complete",
]
