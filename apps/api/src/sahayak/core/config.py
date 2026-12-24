"""Application settings, read from environment variables that start with SAHAYAK_."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlencode

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEV_SECRET = "dev-only-secret-do-not-use-in-production-0123456789"
LLM_PROVIDER_NAMES = ("openrouter", "groq", "google", "mock")


def to_async_url(url: str) -> str:
    """Turn a database URL from a hosting provider into one SQLAlchemy's async drivers accept.

    postgres:// and postgresql:// become postgresql+asyncpg://, sqlite:// becomes
    sqlite+aiosqlite://. For Postgres, the libpq options ``sslmode`` and ``channel_binding``
    are translated, because asyncpg takes ``ssl`` and has no channel binding option.
    """
    for prefix, replacement in (
        ("postgres://", "postgresql+asyncpg://"),
        ("postgresql://", "postgresql+asyncpg://"),
        ("sqlite://", "sqlite+aiosqlite://"),
    ):
        if url.startswith(prefix):
            url = replacement + url[len(prefix) :]
            break

    if url.startswith("postgresql+asyncpg://") and "?" in url:
        base, query = url.split("?", 1)
        params = [
            ("ssl" if key == "sslmode" else key, value)
            for key, value in parse_qsl(query, keep_blank_values=True)
            if key != "channel_binding"
        ]
        url = base + ("?" + urlencode(params) if params else "")
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SAHAYAK_", env_file=".env", extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"
    database_url: str = "sqlite+aiosqlite:///./sahayak.db"
    secret_key: str = DEV_SECRET
    access_token_minutes: int = 15
    refresh_token_days: int = 14
    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:8080"]
    log_level: str = "INFO"
    # None means: plain text in dev, JSON lines everywhere else.
    log_json: bool | None = None

    # The AI model. Providers are tried in this order and the first that works answers. A
    # provider with no key is skipped. "mock" is a scripted stand-in for tests and demos.
    llm_providers: Annotated[list[str], NoDecode] = ["openrouter", "groq", "google"]
    openrouter_api_key: SecretStr | None = None
    openrouter_model: str = "google/gemma-4-31b-it:free"
    groq_api_key: SecretStr | None = None
    groq_model: str = "llama-3.3-70b-versatile"
    google_api_key: SecretStr | None = None
    google_model: str = "gemini-4-hydrogen"
    # "auto" uses Google when its key is set and the built-in local embedder otherwise.
    embeddings_provider: Literal["auto", "google", "local"] = "auto"
    embedding_model: str = "gemini-embedding-001"
    llm_timeout_seconds: float = 45.0
    llm_cooldown_seconds: float = 60.0
    agent_max_steps: int = 6  # model calls in one turn, so a confused model cannot loop forever

    # Voice. Without a Deepgram key the console falls back to the browser's own speech
    # recognition and voice, which cost nothing and need no key.
    deepgram_api_key: SecretStr | None = None
    deepgram_stt_model: str = "nova-3"
    # "multi" lets one sentence mix English and Hindi. "en" or "hi" fixes the language.
    deepgram_stt_language: Literal["multi", "en", "hi"] = "multi"
    deepgram_tts_model: str = "aura-2-thalia-en"  # Aura speaks English; Hindi needs another model
    # What one workspace may use per day. Deepgram bills the audio streamed and the characters
    # spoken, so these keep a public demo from spending the whole free credit.
    voice_daily_minutes: int = 30
    voice_daily_tts_characters: int = 20_000
    voice_session_max_seconds: int = 300

    # Limits that keep one caller from using up everything. They live in this process's memory,
    # so with several server processes each one counts on its own.
    rate_limit_enabled: bool = True
    # Behind a reverse proxy the caller's address is the last entry of X-Forwarded-For. Leave
    # this off when the server is reachable directly, or anyone can claim any address.
    trust_proxy: bool = False
    login_max_failures: int = 5  # wrong passwords per email and address before a lockout
    login_lockout_seconds: int = 900
    voice_starts_per_minute: int = 6  # calls started per signed-in user, sockets opened per address
    public_requests_per_key_minute: int = 120
    public_conversations_per_ip_hour: int = 20
    public_messages_per_conversation_minute: int = 10
    public_chat_token_hours: int = 24  # how long a visitor can come back to the same chat

    # Webhooks the store receives. The worker sends them from this process.
    webhook_worker_enabled: bool = True
    webhook_poll_seconds: float = 3.0
    webhook_max_attempts: int = 6
    # Allows http:// and addresses inside your own network, for trying webhooks on localhost.
    # Leave it off in production, it is what stops a webhook from being aimed at your servers.
    webhook_allow_private: bool = False

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("llm_providers", mode="before")
    @classmethod
    def _split_providers(cls, value: object) -> object:
        if isinstance(value, str):
            value = [item.strip().lower() for item in value.split(",") if item.strip()]
        if isinstance(value, list):
            unknown = [name for name in value if name not in LLM_PROVIDER_NAMES]
            if unknown:
                raise ValueError(
                    f"unknown provider {unknown[0]!r}, use any of {', '.join(LLM_PROVIDER_NAMES)}"
                )
        return value

    @field_validator(
        "openrouter_api_key", "groq_api_key", "google_api_key", "deepgram_api_key", mode="before"
    )
    @classmethod
    def _blank_key_means_none(cls, value: object) -> object:
        # An empty SAHAYAK_GROQ_API_KEY= line copied from .env.example is "not set".
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("secret_key", mode="before")
    @classmethod
    def _empty_secret_means_default(cls, value: object) -> object:
        # An empty SAHAYAK_SECRET_KEY line copied from .env.example must not become an empty key.
        return DEV_SECRET if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _require_real_secret_in_prod(self) -> Settings:
        if self.env == "prod" and (self.secret_key == DEV_SECRET or len(self.secret_key) < 32):
            raise ValueError(
                "SAHAYAK_SECRET_KEY must be a random value of at least 32 characters in prod"
            )
        return self

    @property
    def json_logs(self) -> bool:
        return self.env != "dev" if self.log_json is None else self.log_json

    @property
    def async_database_url(self) -> str:
        return to_async_url(self.database_url)


@lru_cache
def get_settings() -> Settings:
    return Settings()
