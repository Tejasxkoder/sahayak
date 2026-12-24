"""Check that the AI models answer:  python -m sahayak.llm --check

Run it after putting keys in .env. It asks every configured provider one tiny question and
prints which ones work, how fast, and why a failing one failed.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

import httpx

from sahayak.core.config import get_settings
from sahayak.llm.factory import build_llm

HINTS = {
    "auth": "the key was refused: check it is copied whole, with no quotes or spaces",
    "rate_limited": "out of free requests for now: it will work again later",
    "unavailable": "the provider or this model is down or gone: try another model name",
    "rejected": "the request was refused: check the model name",
    "not_configured": "no key set, so it is skipped",
}


async def check() -> int:
    settings = get_settings()
    async with httpx.AsyncClient() as http:
        llm = build_llm(settings, http)
        results = await llm.check()
    if not results:
        print("No providers. Set SAHAYAK_LLM_PROVIDERS or add an API key in .env")
        return 1
    for result in results:
        if result.ok:
            print(f"  ok      {result.name:<11} {result.model}  ({result.latency_ms} ms)")
        else:
            hint = HINTS.get(result.error or "", "")
            print(f"  FAILED  {result.name:<11} {result.model or '-'}  {result.error}: {hint}")
            if result.detail and result.error != "not_configured":
                print(f"          provider said: {result.detail}")
    working = sum(r.ok for r in results)
    print(f"\n{working} of {len(results)} providers working.")
    return 0 if working else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Check the AI model providers.")
    parser.add_argument("--check", action="store_true", required=True, help="ask each provider")
    parser.parse_args()
    sys.exit(asyncio.run(check()))


if __name__ == "__main__":
    main()
