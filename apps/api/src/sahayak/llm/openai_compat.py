"""One client for every provider that speaks the OpenAI chat-completions format.

OpenRouter, Groq and Google's Gemini endpoint all do, so the three differ only in a base URL,
a key, a model name and a few quirks that are handled here and nowhere else:

* OpenRouter sends ``: OPENROUTER PROCESSING`` comment lines and can fail with an error object
  inside a 200 stream.
* Groq reports token usage under ``x_groq``.
* Gemini's streamed tool calls have no ``index``, and Gemini 3 and later want the
  ``thought_signature`` they attach to a tool call sent back with it.

Answers are always requested as a stream. That keeps one parser to test, and a blocking call is
just a stream read to the end.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from sahayak.llm.errors import ErrorKind, ProviderError
from sahayak.llm.types import (
    ChatMessage,
    Completion,
    GenerationOptions,
    StreamItem,
    TextDelta,
    ToolCall,
    ToolSpec,
    Usage,
)

log = logging.getLogger("sahayak.llm")

# Sent for a tool call that came from another provider, so Gemini does not reject the history.
GEMINI_UNSIGNED = {"google": {"thought_signature": "skip_thought_signature_validator"}}


MAX_CALL_ID = 64


def kind_for_status(status: int) -> ErrorKind:
    if status in (401, 403):
        return "auth"
    if status in (402, 429):  # 402 is OpenRouter saying the free credits for today are used up
        return "rate_limited"
    if status in (400, 413, 422):
        return "rejected"
    return "unavailable"  # 404 (model gone), 408, 5xx and anything unexpected


def _shorten(text: str, limit: int = 300) -> str:
    return " ".join(text.split())[:limit]


def _error_message(data: Any) -> str:
    if isinstance(data, list) and data:
        data = data[0]
    if isinstance(data, dict):
        inner = data.get("error", data)
        if isinstance(inner, dict):
            return _shorten(str(inner.get("message") or inner.get("status") or inner))
        return _shorten(str(inner))
    return _shorten(str(data))


@dataclass(slots=True)
class _ToolCallAccumulator:
    """Puts the pieces of streamed tool calls back together.

    OpenAI numbers the calls with ``index``. Gemini does not, so without one, a piece that
    carries an id or a name starts a new call and any other piece continues the last one.
    """

    _by_index: dict[int, dict[str, Any]] = field(default_factory=dict)
    _calls: list[dict[str, Any]] = field(default_factory=list)

    def _new(self) -> dict[str, Any]:
        call: dict[str, Any] = {"id": "", "name": "", "arguments": "", "extra": None}
        self._calls.append(call)
        return call

    def add(self, piece: dict[str, Any]) -> None:
        function = piece.get("function") or {}
        index = piece.get("index")
        if isinstance(index, int):
            call = self._by_index.get(index)
            if call is None:
                call = self._by_index[index] = self._new()
        elif piece.get("id") or function.get("name") or not self._calls:
            call = self._new()
        else:
            call = self._calls[-1]

        if piece.get("id") and not call["id"]:
            call["id"] = str(piece["id"])
        if function.get("name") and not call["name"]:
            call["name"] = str(function["name"])  # some providers repeat it in every piece
        arguments = function.get("arguments")
        if isinstance(arguments, dict):
            call["arguments"] = json.dumps(arguments)
        elif isinstance(arguments, str):
            call["arguments"] += arguments
        extra = piece.get("extra_content")
        if isinstance(extra, dict):
            call["extra"] = {**(call["extra"] or {}), **extra}

    def finish(self) -> tuple[ToolCall, ...]:
        calls: list[ToolCall] = []
        used: set[str] = set()
        for raw in self._calls:
            if not raw["name"]:
                continue  # a call with no name cannot be run, so it is dropped
            call_id = raw["id"]
            if not call_id or len(call_id) > MAX_CALL_ID:
                # A missing id is made up. An absurdly long one would not fit the database, and
                # the id only has to match between the call and its answer, both of which we write.
                call_id = f"call_{uuid.uuid4().hex[:12]}"
            if call_id in used:
                call_id = f"{call_id}_{len(used)}"
            used.add(call_id)
            arguments: dict[str, Any] = {}
            invalid: str | None = None
            text = raw["arguments"].strip()
            if text:
                try:
                    parsed = json.loads(text)
                except ValueError:
                    invalid = "the arguments were not valid JSON"
                else:
                    if isinstance(parsed, dict):
                        arguments = parsed
                    else:
                        invalid = "the arguments were not a JSON object"
            calls.append(ToolCall(call_id, raw["name"], arguments, raw["extra"], invalid))
        return tuple(calls)


@dataclass(slots=True)
class _Stream:
    text: list[str] = field(default_factory=list)
    tools: _ToolCallAccumulator = field(default_factory=_ToolCallAccumulator)
    usage: Usage = field(default_factory=Usage)
    finish_reason: str | None = None
    model: str = ""
    chunks: int = 0


class OpenAICompatProvider:
    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        api_key: str,
        model: str,
        http: httpx.AsyncClient,
        timeout: float = 45.0,
        headers: dict[str, str] | None = None,
        echo_tool_call_extra: bool = False,
        unsigned_tool_call_extra: dict[str, Any] | None = None,
    ) -> None:
        self.name = name
        self.model = model
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._key = api_key
        self._http = http
        self._timeout = httpx.Timeout(connect=10.0, read=timeout, write=15.0, pool=10.0)
        self._headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            **(headers or {}),
        }
        # Only a provider that asks for it gets extra fields back. Groq, for one, rejects
        # fields it does not know.
        self._echo_extra = echo_tool_call_extra
        self._unsigned_extra = unsigned_tool_call_extra

    # ---- request ----------------------------------------------------------------------------

    def _wire_message(self, message: ChatMessage) -> dict[str, Any]:
        if message.role == "tool":
            wire: dict[str, Any] = {
                "role": "tool",
                "tool_call_id": message.tool_call_id,
                "content": message.content or "",
            }
            if message.name:
                wire["name"] = message.name
            return wire
        if message.role == "assistant" and message.tool_calls:
            calls = []
            for call in message.tool_calls:
                wire_call: dict[str, Any] = {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
                }
                if self._echo_extra:
                    extra = call.extra or self._unsigned_extra
                    if extra:
                        wire_call["extra_content"] = extra
                calls.append(wire_call)
            # Some providers want a string here, not null, when there are tool calls.
            return {"role": "assistant", "content": message.content or "", "tool_calls": calls}
        return {"role": message.role, "content": message.content or ""}

    def _body(
        self, messages: list[ChatMessage], tools: list[ToolSpec], options: GenerationOptions
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [self._wire_message(m) for m in messages],
            "stream": True,
            "temperature": options.temperature,
            "max_tokens": options.max_tokens,
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
            body["tool_choice"] = "auto"
        return body

    # ---- errors -----------------------------------------------------------------------------

    def _scrub(self, text: str) -> str:
        return text.replace(self._key, "***") if self._key else text

    def _http_error(self, status: int, raw: bytes, headers: httpx.Headers) -> ProviderError:
        try:
            message = _error_message(json.loads(raw))
        except ValueError:
            message = _shorten(raw.decode(errors="replace"))
        retry_after: float | None = None
        try:
            retry_after = float(headers.get("retry-after", ""))
        except ValueError:
            retry_after = None
        return ProviderError(
            self.name,
            kind_for_status(status),
            self._scrub(message) or f"HTTP {status}",
            status=status,
            retry_after=retry_after,
        )

    def _stream_error(self, error: Any) -> ProviderError:
        """An error object that arrived inside a 200 response."""
        code = error.get("code") if isinstance(error, dict) else None
        status = code if isinstance(code, int) else None
        kind: ErrorKind = kind_for_status(status) if status else "unavailable"
        return ProviderError(self.name, kind, self._scrub(_error_message(error)), status=status)

    # ---- response ---------------------------------------------------------------------------

    async def stream(
        self,
        messages: list[ChatMessage],
        tools: list[ToolSpec] | None = None,
        options: GenerationOptions | None = None,
    ) -> AsyncIterator[StreamItem]:
        body = self._body(messages, tools or [], options or GenerationOptions())
        state = _Stream(model=self.model)
        stray: list[str] = []
        started = time.monotonic()
        try:
            async with self._http.stream(
                "POST", self._url, json=body, headers=self._headers, timeout=self._timeout
            ) as response:
                if response.status_code >= 400:
                    raise self._http_error(
                        response.status_code, await response.aread(), response.headers
                    )
                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line or line.startswith(":") or line.startswith("event:"):
                        continue  # blank lines, keep-alive comments, event names
                    if not line.startswith("data:"):
                        stray.append(line)  # a JSON body that was not sent as a stream
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except ValueError as exc:
                        raise ProviderError(
                            self.name, "unavailable", "the stream held something that is not JSON"
                        ) from exc
                    for text in self._apply(chunk, state):
                        yield TextDelta(text)
                if not state.chunks and stray:
                    for text in self._apply_whole("".join(stray), state):
                        yield TextDelta(text)
        except httpx.TimeoutException as exc:
            raise ProviderError(self.name, "unavailable", "the request timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                self.name, "unavailable", f"network error ({type(exc).__name__})"
            ) from exc

        tool_calls = state.tools.finish()
        text = "".join(state.text)
        if not text.strip() and not tool_calls:
            raise ProviderError(self.name, "unavailable", "the model sent an empty answer")
        yield Completion(
            text=text,
            tool_calls=tool_calls,
            usage=state.usage,
            provider=self.name,
            model=state.model,
            finish_reason=state.finish_reason,
            latency_ms=round((time.monotonic() - started) * 1000),
        )

    def _apply_whole(self, raw: str, state: _Stream) -> list[str]:
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise ProviderError(self.name, "unavailable", "the reply was not a stream") from exc
        if isinstance(data, list) and data:
            data = data[0]
        if not isinstance(data, dict):
            raise ProviderError(self.name, "unavailable", "the reply was not understood")
        return self._apply(data, state)

    def _apply(self, chunk: dict[str, Any], state: _Stream) -> list[str]:
        """Fold one chunk into the running answer. Returns any new text."""
        if chunk.get("error"):
            raise self._stream_error(chunk["error"])
        state.chunks += 1
        if isinstance(chunk.get("model"), str) and chunk["model"]:
            state.model = chunk["model"]  # the model that really answered, for routers like free
        usage = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage")
        if isinstance(usage, dict):
            state.usage = Usage(
                int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
            )
        new_text: list[str] = []
        for choice in (chunk.get("choices") or [])[:1]:
            delta = choice.get("delta") or choice.get("message") or {}
            content = delta.get("content")
            if isinstance(content, str) and content:
                state.text.append(content)
                new_text.append(content)
            for piece in delta.get("tool_calls") or []:
                if isinstance(piece, dict):
                    state.tools.add(piece)
            if choice.get("finish_reason"):
                state.finish_reason = str(choice["finish_reason"])
        return new_text
