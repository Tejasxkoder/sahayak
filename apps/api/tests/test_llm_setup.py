"""Turning settings into a chain of providers, and the command that checks the keys work."""

from __future__ import annotations

import json
import sys
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from llm_fakes import Scripted, delta, err, finish, sse
from sahayak.core.config import Settings, get_settings
from sahayak.llm import ChatMessage, FallbackLLM, LLMUnavailable
from sahayak.llm import __main__ as cli
from sahayak.llm.factory import GOOGLE_URL, GROQ_URL, OPENROUTER_URL, build_llm

HI = [ChatMessage("user", "hi")]
OR_KEY, GROQ_KEY, GOOGLE_KEY = "sk-or-secret-1", "gsk_secret_2", "AIza-secret-3"


@pytest.fixture(autouse=True)
def no_ai_settings_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests state their own settings. Keys exported in the developer's shell must not
    change what they see."""
    for name in (
        "LLM_PROVIDERS",
        "OPENROUTER_API_KEY",
        "GROQ_API_KEY",
        "GOOGLE_API_KEY",
        "OPENROUTER_MODEL",
        "GROQ_MODEL",
        "GOOGLE_MODEL",
        "LLM_TIMEOUT_SECONDS",
        "LLM_COOLDOWN_SECONDS",
        "AGENT_MAX_STEPS",
    ):
        monkeypatch.delenv(f"SAHAYAK_{name}", raising=False)


def make(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)


async def with_http(settings: Settings, handler: Any) -> tuple[FallbackLLM, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return build_llm(settings, http), http


# ---- settings -----------------------------------------------------------------------------


def test_by_default_openrouter_is_tried_first_then_groq_then_google() -> None:
    settings = make()
    assert settings.llm_providers == ["openrouter", "groq", "google"]
    assert settings.openrouter_model == "google/gemma-4-31b-it:free"
    assert settings.groq_model == "llama-3.3-70b-versatile"
    assert settings.google_model == "gemini-4-hydrogen"
    assert settings.openrouter_api_key is None
    assert settings.groq_api_key is None
    assert settings.google_api_key is None


def test_the_order_and_models_come_from_environment_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SAHAYAK_LLM_PROVIDERS", "Groq, openrouter ,")
    monkeypatch.setenv("SAHAYAK_GROQ_MODEL", "llama-3.1-8b-instant")
    settings = make()
    assert settings.llm_providers == ["groq", "openrouter"]
    assert settings.groq_model == "llama-3.1-8b-instant"


def test_an_unknown_provider_name_is_rejected_with_the_valid_ones() -> None:
    with pytest.raises(ValidationError, match="unknown provider 'openai'.*openrouter, groq"):
        make(llm_providers="openrouter,openai")


def test_an_empty_key_line_from_env_example_means_not_set() -> None:
    settings = make(openrouter_api_key="", groq_api_key="   ", google_api_key=None)
    assert settings.openrouter_api_key is None
    assert settings.groq_api_key is None
    assert settings.google_api_key is None


def test_keys_do_not_show_up_when_settings_are_printed_or_logged() -> None:
    settings = make(openrouter_api_key=OR_KEY, groq_api_key=GROQ_KEY, google_api_key=GOOGLE_KEY)
    shown = repr(settings) + str(settings) + json.dumps(settings.model_dump(mode="json"))
    for key in (OR_KEY, GROQ_KEY, GOOGLE_KEY):
        assert key not in shown
    assert settings.openrouter_api_key.get_secret_value() == OR_KEY  # type: ignore[union-attr]


# ---- the chain ----------------------------------------------------------------------------


async def test_no_keys_means_no_providers_and_an_error_that_says_what_to_do() -> None:
    llm, http = await with_http(make(), lambda request: pytest.fail("no request expected"))
    async with http:
        assert llm.provider_names == []
        assert [(s.name, s.state, s.model) for s in llm.status()] == [
            ("openrouter", "not_configured", None),
            ("groq", "not_configured", None),
            ("google", "not_configured", None),
        ]
        with pytest.raises(LLMUnavailable) as raised:
            await llm.complete(HI)
    assert raised.value.code == "llm_not_configured"
    assert "SAHAYAK_OPENROUTER_API_KEY" in raised.value.message


async def test_providers_without_a_key_are_skipped_and_the_rest_keep_their_order() -> None:
    settings = make(openrouter_api_key=OR_KEY, google_api_key=GOOGLE_KEY)
    llm, http = await with_http(settings, lambda request: pytest.fail("no request expected"))
    async with http:
        assert llm.provider_names == ["openrouter", "google"]
        assert [s.name for s in llm.status() if s.state == "not_configured"] == ["groq"]


async def test_the_order_in_settings_is_the_order_tried() -> None:
    settings = make(
        llm_providers=["google", "groq", "openrouter"],
        openrouter_api_key=OR_KEY,
        groq_api_key=GROQ_KEY,
        google_api_key=GOOGLE_KEY,
    )
    llm, http = await with_http(settings, lambda request: pytest.fail("no request expected"))
    async with http:
        assert llm.provider_names == ["google", "groq", "openrouter"]


async def test_each_provider_is_called_at_its_own_address_with_its_own_key_and_model() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "generativelanguage" in request.url.host:
            return sse(delta(content="from google"), finish())
        return httpx.Response(503, json={"error": {"message": "overloaded"}})

    settings = make(
        openrouter_api_key=OR_KEY,
        groq_api_key=GROQ_KEY,
        google_api_key=GOOGLE_KEY,
        openrouter_model="vendor/model-a:free",
        groq_model="model-b",
        google_model="model-c",
    )
    llm, http = await with_http(settings, handler)
    async with http:
        answer = await llm.complete(HI)

    assert answer.text == "from google"
    assert answer.provider == "google"
    assert [str(r.url) for r in seen] == [
        f"{OPENROUTER_URL}/chat/completions",
        f"{GROQ_URL}/chat/completions",
        f"{GOOGLE_URL}/chat/completions",
    ]
    assert [r.headers["authorization"] for r in seen] == [
        f"Bearer {OR_KEY}",
        f"Bearer {GROQ_KEY}",
        f"Bearer {GOOGLE_KEY}",
    ]
    assert [json.loads(r.content)["model"] for r in seen] == [
        "vendor/model-a:free",
        "model-b",
        "model-c",
    ]
    # Only OpenRouter gets its optional attribution headers.
    assert seen[0].headers["x-title"] == "Sahayak"
    assert "x-title" not in seen[1].headers
    assert "x-title" not in seen[2].headers


async def test_a_free_tier_that_is_used_up_moves_on_to_the_next_provider() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "openrouter.ai":
            return httpx.Response(429, headers={"retry-after": "30"}, json={"error": "limit"})
        return sse(delta(content="from groq"), finish())

    settings = make(openrouter_api_key=OR_KEY, groq_api_key=GROQ_KEY)
    llm, http = await with_http(settings, handler)
    async with http:
        first = await llm.complete(HI)
        second = await llm.complete(HI)
    assert first.provider == second.provider == "groq"
    assert {s.name: s.state for s in llm.status()} == {
        "openrouter": "cooling_down",
        "groq": "ready",
        "google": "not_configured",
    }


async def test_no_key_ever_appears_in_an_error_shown_to_the_caller() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers["authorization"]
        return httpx.Response(401, json={"error": {"message": f"bad key {auth}"}})

    settings = make(openrouter_api_key=OR_KEY, groq_api_key=GROQ_KEY)
    llm, http = await with_http(settings, handler)
    async with http:
        with pytest.raises(LLMUnavailable) as raised:
            await llm.complete(HI)
        checks = await llm.check()
    shown = json.dumps([raised.value.message, raised.value.details])
    shown += json.dumps([(c.error, c.detail) for c in checks])
    for key in (OR_KEY, GROQ_KEY):
        assert key not in shown
    assert raised.value.details == [
        {"provider": "openrouter", "outcome": "auth"},
        {"provider": "groq", "outcome": "auth"},
    ]


# ---- python -m sahayak.llm --check --------------------------------------------------------


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> pytest.MonkeyPatch:
    """No .env file and no keys from the developer's own machine."""
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


async def test_check_reports_a_working_provider(
    clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_env.setenv("SAHAYAK_LLM_PROVIDERS", "mock")
    assert await cli.check() == 0
    out = capsys.readouterr().out
    assert "ok" in out
    assert "mock" in out
    assert "1 of 1 providers working" in out


async def test_check_tells_you_when_no_key_is_set(
    clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await cli.check() == 1
    out = capsys.readouterr().out
    assert out.count("FAILED") == 3
    assert "no key set, so it is skipped" in out
    assert "0 of 3 providers working" in out


async def test_check_explains_why_a_provider_failed_without_showing_the_key(
    clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_env.setenv("SAHAYAK_OPENROUTER_API_KEY", OR_KEY)
    clean_env.setattr(
        cli,
        "build_llm",
        lambda settings, http: FallbackLLM([Scripted("openrouter", [err("openrouter", "auth")])]),
    )
    assert await cli.check() == 1
    out = capsys.readouterr().out
    assert "FAILED  openrouter" in out
    assert "the key was refused" in out
    assert "provider said: nope" in out
    assert OR_KEY not in out


def test_the_command_exits_non_zero_when_nothing_works(
    clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_env.setattr(sys, "argv", ["sahayak.llm", "--check"])
    with pytest.raises(SystemExit) as raised:
        cli.main()
    assert raised.value.code == 1

    clean_env.setenv("SAHAYAK_LLM_PROVIDERS", "mock")
    get_settings.cache_clear()
    with pytest.raises(SystemExit) as raised:
        cli.main()
    assert raised.value.code == 0
