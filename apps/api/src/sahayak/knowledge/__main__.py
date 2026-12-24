"""``python -m sahayak.knowledge --check``: does the embedding setup work, and does it tell a
related pair of sentences from an unrelated one?"""

from __future__ import annotations

import asyncio
import sys

import httpx

from sahayak.core.config import get_settings
from sahayak.knowledge.embedder import EmbeddingUnavailable, build_embedder, dot

PAIRS = (
    ("How many days do I have to return an item?", "Items can be returned within 10 days."),
    ("How many days do I have to return an item?", "Wash linen cold and do not tumble dry."),
)


async def check() -> int:
    settings = get_settings()
    async with httpx.AsyncClient() as http:
        try:
            embedder = build_embedder(settings, http)
            print(f"embedder: {embedder.name}")
            vectors = await embedder.embed([t for pair in PAIRS for t in pair])
        except (EmbeddingUnavailable, ValueError) as exc:
            print(f"failed: {getattr(exc, 'message', exc)}")
            return 1
    related = dot(vectors[0], vectors[1])
    unrelated = dot(vectors[2], vectors[3])
    print(f"numbers per vector: {len(vectors[0])}")
    print(f"related pair:   {related:.3f}")
    print(f"unrelated pair: {unrelated:.3f}")
    print(f"search treats {embedder.min_similarity} or more as an answer on its own")
    if related <= unrelated:
        print("warning: the related pair did not score higher than the unrelated one")
        return 1
    return 0


if __name__ == "__main__":
    if "--check" not in sys.argv[1:]:
        print("usage: python -m sahayak.knowledge --check")
        raise SystemExit(2)
    raise SystemExit(asyncio.run(check()))
