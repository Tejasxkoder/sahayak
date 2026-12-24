from __future__ import annotations

from fastapi import APIRouter

from sahayak.api.routes import (
    api_keys,
    audit,
    auth,
    conversations,
    customers,
    demo,
    evals,
    knowledge,
    llm,
    me,
    orders,
    public,
    refunds,
    team,
    voice,
    webhooks,
    workspace,
)

# Everything the console and the public API call lives under /api/v1.
api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(me.router)
api_router.include_router(workspace.router)
api_router.include_router(demo.router)
api_router.include_router(team.router)
api_router.include_router(customers.router)
api_router.include_router(orders.router)
api_router.include_router(refunds.router)
api_router.include_router(knowledge.router)
api_router.include_router(evals.router)
api_router.include_router(audit.router)
api_router.include_router(conversations.router)
api_router.include_router(llm.router)
api_router.include_router(voice.router)
api_router.include_router(api_keys.router)
api_router.include_router(webhooks.router)
api_router.include_router(public.router)
