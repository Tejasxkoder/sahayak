"""Application factory. Run it with ``uvicorn --factory sahayak.main:create_app``."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncEngine

from sahayak import __version__
from sahayak.api.router import api_router
from sahayak.api.routes import health
from sahayak.core.config import Settings, get_settings
from sahayak.core.errors import install_error_handlers
from sahayak.core.logging import configure_logging
from sahayak.core.middleware import REQUEST_ID_HEADER, RequestContextMiddleware
from sahayak.core.public_cors import PublicCORSMiddleware
from sahayak.core.ratelimit import RateLimiter
from sahayak.core.security import PasswordService
from sahayak.db.session import make_engine, make_sessionmaker
from sahayak.knowledge import Embedder, build_embedder
from sahayak.llm import FallbackLLM, build_llm
from sahayak.services import webhooks as webhook_service
from sahayak.voice import Voice, build_voice

DESCRIPTION = (
    "Backend for Sahayak, an AI customer support agent for online stores. "
    "Sign in with `POST /api/v1/auth/login`, then send the access token as a bearer token."
)


def create_app(
    settings: Settings | None = None,
    *,
    engine: AsyncEngine | None = None,
    llm: FallbackLLM | None = None,
    embedder: Embedder | None = None,
    voice: Voice | None = None,
) -> FastAPI:
    """Build the app. Tests pass their own settings, engine and model, and nothing global is
    touched."""
    settings = settings or get_settings()
    configure_logging(settings)
    owns_engine = engine is None
    engine = engine or make_engine(settings.async_database_url)
    http = httpx.AsyncClient()  # shared by every AI provider. Connects only when first used
    llm = llm or build_llm(settings, http)
    embedder = embedder or build_embedder(settings, http)
    voice = voice or build_voice(settings, http)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        stop = asyncio.Event()
        worker = None
        if settings.webhook_worker_enabled:
            worker = asyncio.create_task(
                webhook_service.run_worker(app.state.sessionmaker, http, settings, stop)
            )
        yield
        stop.set()
        if worker is not None:
            await worker
        await http.aclose()
        if owns_engine:
            await engine.dispose()

    app = FastAPI(
        title="Sahayak API",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
        openapi_tags=[
            {"name": "auth", "description": "Sign up, sign in, tokens"},
            {"name": "workspace", "description": "The store and its policy limits"},
            {"name": "team", "description": "Members and roles"},
            {"name": "customers", "description": "The store's shoppers"},
            {"name": "orders", "description": "Orders, refunds and the return policy"},
            {"name": "audit", "description": "Who did what"},
            {"name": "conversations", "description": "Chats with the AI agent"},
            {
                "name": "voice",
                "description": "Talking to the agent: sessions, the live socket, usage",
            },
            {"name": "evals", "description": "The evaluation dataset and past runs"},
            {"name": "api keys", "description": "Keys for the store's website and server"},
            {"name": "webhooks", "description": "Events sent to the store, signed"},
            {
                "name": "public",
                "description": "For the store's website and server, with an API key. "
                "Customer-safe: no tool calls or internal data",
            },
            {"name": "llm", "description": "Which AI models are set up and whether they answer"},
            {"name": "health", "description": "Liveness and readiness probes"},
        ],
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = make_sessionmaker(engine)
    app.state.passwords = PasswordService(fast=settings.env == "test")
    app.state.llm = llm
    app.state.embedder = embedder
    app.state.voice = voice
    app.state.limiter = RateLimiter(enabled=settings.rate_limit_enabled)
    app.state.http = http

    # Added last runs first, so CORS answers browser preflight requests before anything else.
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", REQUEST_ID_HEADER],
        expose_headers=[REQUEST_ID_HEADER],
        max_age=600,
    )
    # Outermost, so a store's page gets its preflight answered here, before the console's list.
    app.add_middleware(PublicCORSMiddleware)
    install_error_handlers(app)

    app.include_router(health.router)
    app.include_router(api_router)
    return app
