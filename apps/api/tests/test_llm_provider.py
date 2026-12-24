"""The OpenAI-shaped client, against recorded-style streams. No network is used.

The streams below copy the shapes the real providers send, including their quirks. Whether
the live services still behave this way is checked by ``python -m sahayak.llm --check``.
"""

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from llm_fakes import delta, finish, sse
from sahayak.llm import ChatMessage, Completion, ProviderError, TextDelta, ToolCall, ToolSpec
from sahayak.llm.openai_compat import GEMINI_UNSIGNED, OpenAICompatProvider, kind_for_status

KEY = "sk-secret-key-123"
Handler = Callable[[httpx.Request], httpx.Response]

WEATHER = ToolSpec(
    "get_order", "Look up an order", {"type": "object", "properties": {"order_number": {}}}
)


@asynccontextmanager
async def provider(handler: Handler, **options: Any) -> AsyncIterator[OpenAICompatProvider]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        yield OpenAICompatProvider(
            name=options.pop("name", "groq"),
            base_url="https://api.example.test/v1/",
            api_key=KEY,
            model=options.pop("model", "model-one"),
            http=http,
            **options,
        )


async def collect(
    p: OpenAICompatProvider, messages: list[ChatMessage] | None = None, tools: Any = None
) -> tuple[str, Completion]:
    pieces: list[str] = []
    final: Completion | None = None
    async for item in p.stream(messages or [ChatMessage("user", "hi")], tools):
        if isinstance(item, TextDelta):
            pieces.append(item.text)
        elif isinstance(item, Completion):
            final = item
    assert final is not None
    return "".join(pieces), final


# ---- what is sent -------------------------------------------------------------------------


async def test_the_request_has_the_openai_shape() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return sse(delta(content="ok"), finish())

    async with provider(handler, headers={"X-Title": "Sahayak"}) as p:
        history = [
            ChatMessage("system", "Be brief."),
            ChatMessage("user", "where is SN-1?"),
            ChatMessage(
                "assistant",
                None,
                tool_calls=(ToolCall("call_1", "get_order", {"order_number": "SN-1"}),),
            ),
            ChatMessage("tool", '{"found": true}', tool_call_id="call_1", name="get_order"),
        ]
        await collect(p, history, [WEATHER])

    assert seen["url"] == "https://api.example.test/v1/chat/completions"
    assert seen["auth"] == f"Bearer {KEY}"
    body = seen["body"]
    assert body["model"] == "model-one" and body["stream"] is True
    assert body["tool_choice"] == "auto"
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "get_order",
                "description": "Look up an order",
                "parameters": WEATHER.parameters,
            },
        }
    ]
    assert body["messages"][2] == {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "get_order", "arguments": '{"order_number": "SN-1"}'},
            }
        ],
    }
    assert body["messages"][3] == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": '{"found": true}',
        "name": "get_order",
    }


async def test_no_tools_means_no_tool_fields() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return sse(delta(content="ok"), finish())

    async with provider(handler) as p:
        await collect(p)
    assert "tools" not in bodies[0] and "tool_choice" not in bodies[0]


# ---- text ---------------------------------------------------------------------------------


async def test_text_arrives_piece_by_piece_then_as_a_whole() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return sse(
            ": OPENROUTER PROCESSING",
            {**delta(content="Namaste, "), "model": "google/gemma-4-31b-it:free"},
            delta(content="kaise "),
            delta(content="help karoon?"),
            finish(usage={"prompt_tokens": 40, "completion_tokens": 7}),
        )

    async with provider(handler) as p:
        text, final = await collect(p)
    assert text == final.text == "Namaste, kaise help karoon?"
    assert final.model == "google/gemma-4-31b-it:free"  # the model that really answered
    assert final.provider == "groq"
    assert final.finish_reason == "stop"
    assert (final.usage.prompt_tokens, final.usage.completion_tokens) == (40, 7)
    assert final.tool_calls == ()


async def test_groq_reports_usage_under_x_groq() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        usage = {"prompt_tokens": 11, "completion_tokens": 3}
        return sse(delta(content="hi"), finish(x_groq={"usage": usage}))

    async with provider(handler) as p:
        _, final = await collect(p)
    assert (final.usage.prompt_tokens, final.usage.completion_tokens) == (11, 3)


# ---- tool calls ---------------------------------------------------------------------------


async def test_a_tool_call_split_across_chunks_is_put_back_together() -> None:
    def piece(index: int, **fields: Any) -> dict[str, Any]:
        return delta(tool_calls=[{"index": index, **fields}])

    def handler(_: httpx.Request) -> httpx.Response:
        return sse(
            piece(0, id="call_a", type="function", function={"name": "get_order", "arguments": ""}),
            piece(0, function={"arguments": '{"order_'}),
            piece(0, function={"arguments": 'number": "SN-48213"}'}),
            piece(1, id="call_b", function={"name": "check_return_policy", "arguments": "{}"}),
            finish("tool_calls"),
        )

    async with provider(handler) as p:
        text, final = await collect(p, tools=[WEATHER])
    assert text == ""
    assert [(c.id, c.name, c.arguments) for c in final.tool_calls] == [
        ("call_a", "get_order", {"order_number": "SN-48213"}),
        ("call_b", "check_return_policy", {}),
    ]
    assert final.finish_reason == "tool_calls"


async def test_gemini_style_calls_without_an_index() -> None:
    signature = {"google": {"thought_signature": "sig-abc"}}

    def handler(_: httpx.Request) -> httpx.Response:
        return sse(
            delta(
                tool_calls=[
                    {
                        "id": "g1",
                        "type": "function",
                        "function": {"name": "get_order", "arguments": '{"order_number": "SN-1"}'},
                        "extra_content": signature,
                    },
                    {
                        "id": "g2",
                        "type": "function",
                        "function": {"name": "get_order", "arguments": '{"order_number": "SN-2"}'},
                    },
                ]
            ),
            finish("tool_calls"),
        )

    async with provider(handler, name="google") as p:
        _, final = await collect(p)
    first, second = final.tool_calls
    assert first.arguments == {"order_number": "SN-1"} and first.extra == signature
    assert second.arguments == {"order_number": "SN-2"} and second.extra is None


async def test_a_call_without_an_id_gets_one() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        call = {"function": {"name": "get_order", "arguments": "{}"}}
        return sse(delta(tool_calls=[call, call]), finish("tool_calls"))

    async with provider(handler) as p:
        _, final = await collect(p)
    ids = [c.id for c in final.tool_calls]
    assert len(ids) == 2 and len(set(ids)) == 2 and all(ids)


async def test_an_absurdly_long_call_id_is_replaced_so_it_fits_the_database() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        call = {"id": "x" * 500, "function": {"name": "get_order", "arguments": "{}"}}
        return sse(delta(tool_calls=[call]), finish("tool_calls"))

    async with provider(handler) as p:
        _, final = await collect(p)
    (call,) = final.tool_calls
    assert call.id.startswith("call_") and len(call.id) <= 64


@pytest.mark.parametrize(
    ("arguments", "valid"),
    [("not json", False), ("[1, 2]", False), ('"text"', False), ("", True), ("{}", True)],
)
async def test_bad_tool_arguments_are_flagged_not_run(arguments: str, valid: bool) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        call = {"index": 0, "id": "c", "function": {"name": "get_order", "arguments": arguments}}
        return sse(delta(tool_calls=[call]), finish("tool_calls"))

    async with provider(handler) as p:
        _, final = await collect(p)
    (call,) = final.tool_calls
    assert (call.invalid is None) is valid
    assert call.arguments == {}


async def test_a_nameless_tool_call_is_dropped() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        junk = {"index": 0, "id": "x", "function": {"arguments": "{}"}}
        return sse(delta(content="Done."), delta(tool_calls=[junk]), finish())

    async with provider(handler) as p:
        _, final = await collect(p)
    assert final.tool_calls == ()


# ---- sending tool calls back --------------------------------------------------------------


def history_with_call(extra: dict[str, Any] | None) -> list[ChatMessage]:
    call = ToolCall("c1", "get_order", {"order_number": "SN-1"}, extra)
    return [
        ChatMessage("user", "hi"),
        ChatMessage("assistant", None, tool_calls=(call,)),
        ChatMessage("tool", "{}", tool_call_id="c1", name="get_order"),
    ]


async def test_gemini_gets_its_signature_back_and_a_sentinel_when_there_is_none() -> None:
    google = {"echo_tool_call_extra": True, "unsigned_tool_call_extra": GEMINI_UNSIGNED}
    signed = {"google": {"thought_signature": "sig-abc"}}

    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return sse(delta(content="ok"), finish())

    async with provider(handler, name="google", **google) as p:
        await collect(p, history_with_call(signed))
        await collect(p, history_with_call(None))  # the call came from another provider
    assert bodies[0]["messages"][1]["tool_calls"][0]["extra_content"] == signed
    sentinel = bodies[1]["messages"][1]["tool_calls"][0]["extra_content"]
    assert sentinel == {"google": {"thought_signature": "skip_thought_signature_validator"}}


async def test_other_providers_never_get_fields_they_do_not_know() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return sse(delta(content="ok"), finish())

    async with provider(handler) as p:  # echo_tool_call_extra is off by default
        await collect(p, history_with_call({"google": {"thought_signature": "sig-abc"}}))
    assert "extra_content" not in bodies[0]["messages"][1]["tool_calls"][0]


# ---- failures -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (401, "auth"),
        (403, "auth"),
        (402, "rate_limited"),
        (429, "rate_limited"),
        (400, "rejected"),
        (413, "rejected"),
        (422, "rejected"),
        (404, "unavailable"),
        (408, "unavailable"),
        (500, "unavailable"),
        (503, "unavailable"),
        (529, "unavailable"),
    ],
)
def test_status_codes_map_to_kinds(status: int, kind: str) -> None:
    assert kind_for_status(status) == kind


async def test_an_error_response_becomes_a_provider_error() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        body = {"error": {"message": f"Invalid API key {KEY}. Get one at the console."}}
        return httpx.Response(401, json=body)

    async with provider(handler) as p:
        with pytest.raises(ProviderError) as caught:
            await collect(p)
    error = caught.value
    assert (error.provider, error.kind, error.status) == ("groq", "auth", 401)
    assert KEY not in error.message and "***" in error.message
    assert KEY not in str(error)


async def test_rate_limits_carry_retry_after() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429, json={"error": {"message": "slow down"}}, headers={"retry-after": "17"}
        )

    async with provider(handler) as p:
        with pytest.raises(ProviderError) as caught:
            await collect(p)
    assert caught.value.kind == "rate_limited" and caught.value.retry_after == 17.0


async def test_an_error_body_shaped_like_a_list_is_read() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json=[{"error": {"message": "model not found", "code": 400}}])

    async with provider(handler) as p:
        with pytest.raises(ProviderError) as caught:
            await collect(p)
    assert caught.value.kind == "rejected" and caught.value.message == "model not found"


async def test_a_body_that_is_not_json_is_still_reported() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="<html>Bad gateway</html>")

    async with provider(handler) as p:
        with pytest.raises(ProviderError) as caught:
            await collect(p)
    assert caught.value.kind == "unavailable" and "Bad gateway" in caught.value.message


async def test_an_error_inside_a_200_stream_is_an_error() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        error = {"error": {"code": 429, "message": "free quota used up"}}
        return sse(delta(content="Par"), error)

    async with provider(handler) as p:
        seen: list[Any] = []
        with pytest.raises(ProviderError) as caught:
            async for item in p.stream([ChatMessage("user", "hi")]):
                seen.append(item)
    assert caught.value.kind == "rate_limited"
    assert [i.text for i in seen if isinstance(i, TextDelta)] == ["Par"]  # sent before it broke


async def test_an_empty_answer_is_a_failure_not_a_reply() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return sse(delta(content=""), finish())

    async with provider(handler) as p:
        with pytest.raises(ProviderError) as caught:
            await collect(p)
    assert caught.value.kind == "unavailable" and "empty" in caught.value.message


async def test_garbage_in_the_stream_is_a_failure() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return sse("data: {not json")

    async with provider(handler) as p:
        with pytest.raises(ProviderError) as caught:
            await collect(p)
    assert caught.value.kind == "unavailable"


async def test_timeouts_and_network_errors_are_unavailable() -> None:
    def slow(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow")

    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    for handler, word in ((slow, "timed out"), (down, "network")):
        async with provider(handler) as p:
            with pytest.raises(ProviderError) as caught:
                await collect(p)
        assert caught.value.kind == "unavailable" and word in caught.value.message


async def test_a_plain_json_answer_is_understood_too() -> None:
    whole = {
        "model": "m",
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "w1",
                            "type": "function",
                            "function": {
                                "name": "get_order",
                                "arguments": '{"order_number":"SN-9"}',
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 5, "completion_tokens": 2},
    }

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=whole)

    async with provider(handler) as p:
        _, final = await collect(p)
    assert final.tool_calls[0].arguments == {"order_number": "SN-9"}
    assert final.usage.prompt_tokens == 5
