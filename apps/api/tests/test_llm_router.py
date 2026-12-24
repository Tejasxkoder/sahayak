"""The fallback chain, with scripted providers and a clock the test controls."""

import pytest

from llm_fakes import Clock, Scripted, err
from sahayak.llm import (
    ChatMessage,
    Completion,
    FallbackLLM,
    LLMUnavailable,
    StreamReset,
)
from sahayak.llm.router import AUTH_COOLDOWN

HI = [ChatMessage("user", "hi")]


async def answer(llm: FallbackLLM) -> tuple[str, list[object]]:
    items = [item async for item in llm.stream(HI)]
    finals = [i for i in items if isinstance(i, Completion)]
    assert len(finals) == 1
    return finals[0].provider, items


async def test_the_first_provider_that_works_answers() -> None:
    first, second = Scripted("openrouter", ["hello"]), Scripted("groq", ["hola"])
    who, _ = await answer(FallbackLLM([first, second]))
    assert who == "openrouter" and second.calls == 0


@pytest.mark.parametrize("kind", ["rate_limited", "unavailable", "auth", "rejected"])
async def test_any_failure_moves_on_to_the_next_provider(kind: str) -> None:
    first = Scripted("openrouter", [err("openrouter", kind)])
    second = Scripted("groq", ["hola"])
    who, _ = await answer(FallbackLLM([first, second]))
    assert who == "groq"


async def test_a_failed_provider_is_skipped_until_its_cooldown_ends() -> None:
    clock = Clock()
    first = Scripted("openrouter", [err("openrouter", "unavailable"), "back again"])
    second = Scripted("groq", ["hola"])
    llm = FallbackLLM([first, second], cooldown_seconds=60, clock=clock)

    assert (await answer(llm))[0] == "groq"
    assert first.calls == 1
    clock.now += 30
    assert (await answer(llm))[0] == "groq" and first.calls == 1  # still cooling, not even tried
    clock.now += 31
    assert (await answer(llm))[0] == "openrouter" and first.calls == 2


async def test_retry_after_sets_the_cooldown() -> None:
    clock = Clock()
    first = Scripted("openrouter", [err("openrouter", "rate_limited", retry_after=300), "ok"])
    llm = FallbackLLM([first, Scripted("groq", ["hola"])], cooldown_seconds=60, clock=clock)
    await answer(llm)
    clock.now += 200
    assert (await answer(llm))[0] == "groq"  # 60 s would be over, but it asked for 300
    clock.now += 101
    assert (await answer(llm))[0] == "openrouter"


async def test_a_bad_key_is_not_retried_for_ten_minutes() -> None:
    clock = Clock()
    first = Scripted("groq", [err("groq", "auth"), "fixed"])
    llm = FallbackLLM([first, Scripted("google", ["hi"])], cooldown_seconds=60, clock=clock)
    await answer(llm)
    clock.now += AUTH_COOLDOWN - 1
    assert (await answer(llm))[0] == "google"
    clock.now += 2
    assert (await answer(llm))[0] == "groq"


async def test_a_rejected_request_does_not_bench_the_provider() -> None:
    first = Scripted("openrouter", [err("openrouter", "rejected"), "fine"])
    llm = FallbackLLM([first, Scripted("groq", ["hola"])])
    assert (await answer(llm))[0] == "groq"
    assert (await answer(llm))[0] == "openrouter"  # the next, different request may be fine


async def test_a_provider_that_fails_midway_makes_the_next_start_over() -> None:
    first = Scripted("openrouter", [("Your order is", err("openrouter", "unavailable"))])
    llm = FallbackLLM([first, Scripted("groq", ["Order delivered."])])
    who, items = await answer(llm)
    kinds = [type(i).__name__ for i in items]
    assert kinds == ["TextDelta", "StreamReset", "TextDelta", "Completion"]
    reset = next(i for i in items if isinstance(i, StreamReset))
    assert reset.provider == "openrouter" and who == "groq"


async def test_a_failure_before_any_text_sends_no_reset() -> None:
    first = Scripted("openrouter", [err("openrouter", "unavailable")])
    _, items = await answer(FallbackLLM([first, Scripted("groq", ["ok"])]))
    assert not any(isinstance(i, StreamReset) for i in items)


async def test_when_everyone_fails_the_caller_hears_what_was_tried() -> None:
    clock = Clock()
    llm = FallbackLLM(
        [
            Scripted("openrouter", [err("openrouter", "rate_limited")]),
            Scripted("groq", [err("groq", "auth")]),
            Scripted("google", [err("google", "unavailable")]),
        ],
        clock=clock,
    )
    with pytest.raises(LLMUnavailable) as caught:
        await answer(llm)
    assert caught.value.status_code == 503 and caught.value.code == "llm_unavailable"
    assert caught.value.details == [
        {"provider": "openrouter", "outcome": "rate_limited"},
        {"provider": "groq", "outcome": "auth"},
        {"provider": "google", "outcome": "unavailable"},
    ]

    # Straight after, all three are cooling down, and the error says so without calling anyone.
    with pytest.raises(LLMUnavailable) as again:
        await answer(llm)
    assert {d["outcome"] for d in again.value.details} == {"cooling_down"}


async def test_with_no_provider_set_up_the_error_says_how_to_fix_it() -> None:
    llm = FallbackLLM([], not_configured=["openrouter", "groq"])
    with pytest.raises(LLMUnavailable) as caught:
        await answer(llm)
    assert caught.value.code == "llm_not_configured"
    assert "SAHAYAK_OPENROUTER_API_KEY" in caught.value.message
    assert caught.value.details == [
        {"provider": "openrouter", "outcome": "not_configured"},
        {"provider": "groq", "outcome": "not_configured"},
    ]


async def test_a_success_clears_the_last_error() -> None:
    clock = Clock()
    first = Scripted("openrouter", [err("openrouter", "unavailable"), "ok"])
    llm = FallbackLLM([first, Scripted("groq", ["hola"])], cooldown_seconds=10, clock=clock)
    await answer(llm)
    assert llm.status()[0].last_error == "unavailable"
    clock.now += 11
    await answer(llm)
    assert llm.status()[0].last_error is None


async def test_complete_returns_the_whole_answer() -> None:
    llm = FallbackLLM([Scripted("groq", ["all of it"])])
    done = await llm.complete(HI)
    assert done.text == "all of it" and done.provider == "groq"


async def test_status_lists_ready_cooling_and_missing_providers() -> None:
    clock = Clock()
    llm = FallbackLLM(
        [
            Scripted("openrouter", [err("openrouter", "rate_limited", retry_after=120)]),
            Scripted("groq", ["ok"]),
        ],
        not_configured=["google"],
        clock=clock,
    )
    await answer(llm)
    by_name = {s.name: s for s in llm.status()}
    assert by_name["openrouter"].state == "cooling_down"
    assert by_name["openrouter"].cooling_seconds == 120
    assert by_name["openrouter"].last_error == "rate_limited"
    assert by_name["groq"].state == "ready"
    assert by_name["google"].state == "not_configured" and by_name["google"].model is None


async def test_check_asks_every_provider_and_does_not_bench_the_failures() -> None:
    clock = Clock()
    good = Scripted("groq", ["OK"], model="llama")
    bad = Scripted("openrouter", [err("openrouter", "auth")])
    llm = FallbackLLM([bad, good], not_configured=["google"], clock=clock)

    results = {r.name: r for r in await llm.check()}
    assert results["groq"].ok and results["groq"].model == "llama"
    assert results["openrouter"].error == "auth" and results["openrouter"].detail == "nope"
    assert results["google"].error == "not_configured"
    assert llm.status()[0].state == "ready"  # checking is not a reason to skip it afterwards


async def test_a_good_check_lifts_a_cooldown() -> None:
    clock = Clock()
    first = Scripted("openrouter", [err("openrouter", "auth"), "OK"])
    llm = FallbackLLM([first, Scripted("groq", ["hola"])], clock=clock)
    await answer(llm)
    assert llm.status()[0].state == "cooling_down"
    await llm.check()  # the key was fixed in the meantime
    assert llm.status()[0].state == "ready"
