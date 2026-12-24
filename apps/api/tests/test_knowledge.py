"""The knowledge base: chunking, embeddings, search, the endpoints and the agent's use of it.

A first pass. The full set (Postgres, the real Google embedder, retrieval quality on a
labelled set) comes with the evals.
"""

from __future__ import annotations

import json
import math
from typing import Any

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from chat_support import reply_of, say, start, tool_results, tools_used
from sahayak.knowledge import EmbeddingUnavailable, LocalHashEmbedder, OpenAICompatEmbedder
from sahayak.knowledge.chunker import MAX_CHARS, chunk_markdown
from sahayak.knowledge.embedder import dot
from sahayak.models import KnowledgeChunk
from support import API, bearer, register

Store = dict[str, dict[str, Any]]

ARTICLE = {
    "title": "Gift wrapping",
    "content": "# Gift wrapping\n\n## Price\nGift wrapping costs Rs 49 per order and includes a "
    "handwritten card.",
    "source": "Help centre",
}


async def load_examples(client: httpx.AsyncClient, store: Store) -> dict[str, Any]:
    response = await client.post(f"{API}/knowledge/examples", headers=bearer(store["admin"]))
    assert response.status_code == 201, response.text
    return response.json()


async def search(client: httpx.AsyncClient, caller: dict[str, Any], query: str) -> dict[str, Any]:
    response = await client.post(
        f"{API}/knowledge/search", headers=bearer(caller), json={"query": query}
    )
    assert response.status_code == 200, response.text
    return response.json()


# ---- chunking and embedding ---------------------------------------------------------------


def test_the_chunker_follows_headings_and_keeps_passages_short() -> None:
    long_paragraph = " ".join(f"Sentence number {n} is here." for n in range(80))
    pieces = chunk_markdown(f"# Title\n\n## First\nShort text.\n\n## Second\n{long_paragraph}")
    assert [p.heading for p in pieces][:2] == ["First", "Second"]
    assert pieces[0].text == "Short text."
    assert len(pieces) > 3  # the long section was cut up
    assert all(0 < len(p.text) <= MAX_CHARS * 1.3 for p in pieces)
    assert chunk_markdown("   \n\n  ") == []


async def test_the_local_embedder_is_steady_and_tells_related_from_unrelated() -> None:
    embedder = LocalHashEmbedder()
    question, related, unrelated = await embedder.embed(
        [
            "how many days do I have to return an item",
            "Items can be returned within 10 days of delivery",
            "Wash linen in cold water and do not tumble dry",
        ]
    )
    assert len(question) == 768
    assert math.isclose(dot(question, question), 1.0, rel_tol=1e-6)
    assert dot(question, related) > dot(question, unrelated) + 0.1
    again, *_ = await embedder.embed(["how many days do I have to return an item"])
    assert again == question  # the same text gives the same numbers, in any process


async def test_the_google_style_embedder_cuts_long_vectors_and_never_leaks_its_key() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.headers["authorization"] == "Bearer bad-key":
            return httpx.Response(401, json={"error": {"message": "key bad-key is invalid"}})
        count = len(json.loads(request.content)["input"])
        data = [{"index": i, "embedding": [3.0, 4.0] + [0.0] * 3070} for i in range(count)]
        return httpx.Response(200, json={"data": list(reversed(data))})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        good = OpenAICompatEmbedder(
            base_url="https://example.test/v1", api_key="k", model="m", http=http
        )
        vectors = await good.embed(["one", "two"])
        assert [len(v) for v in vectors] == [768, 768]
        assert math.isclose(vectors[0][0], 0.6) and math.isclose(vectors[0][1], 0.8)
        assert good.name == "google:m:768"

        bad = OpenAICompatEmbedder(
            base_url="https://example.test/v1", api_key="bad-key", model="m", http=http
        )
        with pytest.raises(EmbeddingUnavailable) as raised:
            await bad.embed(["one"])
        assert "401" in str(raised.value) and "bad-key" not in str(raised.value)


# ---- the endpoints ------------------------------------------------------------------------


async def test_an_admin_adds_an_article_and_anyone_on_the_team_can_read_it(
    client: httpx.AsyncClient, store: Store
) -> None:
    denied = await client.post(
        f"{API}/knowledge/documents", headers=bearer(store["agent"]), json=ARTICLE
    )
    assert denied.status_code == 403

    created = await client.post(
        f"{API}/knowledge/documents", headers=bearer(store["admin"]), json=ARTICLE
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["title"] == "Gift wrapping" and body["chunks"] >= 1 and body["stale_chunks"] == 0
    assert body["passages"][0]["heading"] == "Price"

    listed = await client.get(f"{API}/knowledge/documents", headers=bearer(store["viewer"]))
    assert [d["title"] for d in listed.json()["items"]] == ["Gift wrapping"]
    one = await client.get(
        f"{API}/knowledge/documents/{body['id']}", headers=bearer(store["viewer"])
    )
    assert one.json()["content"].startswith("# Gift wrapping")

    again = await client.post(
        f"{API}/knowledge/documents", headers=bearer(store["admin"]), json=ARTICLE
    )
    assert again.status_code == 409 and again.json()["error"]["code"] == "document_exists"
    blank = await client.post(
        f"{API}/knowledge/documents",
        headers=bearer(store["admin"]),
        json={"title": "x", "content": "   "},
    )
    assert blank.status_code == 422


async def test_the_examples_load_once_and_are_found_by_a_question(
    client: httpx.AsyncClient, store: Store
) -> None:
    first = await load_examples(client, store)
    assert first["added"] == 8 and first["skipped"] == 0
    second = await load_examples(client, store)
    assert second == {"added": 0, "skipped": 8}

    found = await search(client, store["viewer"], "how many days do I have to return an item?")
    assert found["results"][0]["title"] == "Returns and refunds"
    assert found["results"][0]["heading"] == "Return window"
    assert found["stale_chunks"] == 0
    cod = await search(client, store["viewer"], "is cash on delivery available?")
    # The Hinglish article answers this just as well, so either may come first.
    assert cod["results"][0]["title"] in {"Payment methods", "Hinglish quick answers"}


async def test_a_question_the_articles_do_not_cover_finds_nothing(
    client: httpx.AsyncClient, store: Store
) -> None:
    await load_examples(client, store)
    for query in ("who is the prime minister of India", "do you sell running shoes"):
        assert (await search(client, store["viewer"], query))["results"] == []


async def test_changing_an_article_changes_what_search_finds_and_deleting_removes_it(
    client: httpx.AsyncClient, store: Store
) -> None:
    created = (
        await client.post(
            f"{API}/knowledge/documents", headers=bearer(store["admin"]), json=ARTICLE
        )
    ).json()
    assert (await search(client, store["viewer"], "gift wrapping price"))["results"]

    patched = await client.patch(
        f"{API}/knowledge/documents/{created['id']}",
        headers=bearer(store["admin"]),
        json={"content": "# Gift wrapping\n\n## Price\nGift wrapping is free this season."},
    )
    assert patched.status_code == 200 and "free this season" in patched.json()["content"]
    top = (await search(client, store["viewer"], "gift wrapping price"))["results"][0]
    assert "free this season" in top["text"]

    deleted = await client.delete(
        f"{API}/knowledge/documents/{created['id']}", headers=bearer(store["admin"])
    )
    assert deleted.status_code == 204
    assert (await search(client, store["viewer"], "gift wrapping price"))["results"] == []
    gone = await client.get(
        f"{API}/knowledge/documents/{created['id']}", headers=bearer(store["admin"])
    )
    assert gone.status_code == 404 and gone.json()["error"]["code"] == "document_not_found"


async def test_a_workspace_only_sees_its_own_articles(
    client: httpx.AsyncClient, store: Store
) -> None:
    await load_examples(client, store)
    other = await register(
        client, email="owner@other.in", workspace_name="Other", full_name="Other Owner"
    )
    assert (await client.get(f"{API}/knowledge/documents", headers=bearer(other))).json()[
        "total"
    ] == 0
    assert (await search(client, other, "how many days do I have to return"))["results"] == []


async def test_passages_made_by_another_embedder_wait_for_a_reindex(
    client: httpx.AsyncClient, store: Store, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    await load_examples(client, store)
    async with sessionmaker() as session:
        await session.execute(update(KnowledgeChunk).values(embedding_model="old-model:768"))
        await session.commit()

    blind = await search(client, store["viewer"], "how many days do I have to return an item?")
    assert blind["results"] == [] and blind["stale_chunks"] > 0
    listed = await client.get(f"{API}/knowledge/documents", headers=bearer(store["viewer"]))
    assert all(d["stale_chunks"] == d["chunks"] for d in listed.json()["items"])

    done = await client.post(f"{API}/knowledge/reindex", headers=bearer(store["admin"]))
    assert done.json()["reindexed"] == blind["stale_chunks"]
    sighted = await search(client, store["viewer"], "how many days do I have to return an item?")
    assert sighted["results"][0]["title"] == "Returns and refunds"


# ---- the agent ----------------------------------------------------------------------------


async def test_the_agent_answers_a_store_question_from_the_articles_and_cites_it(
    client: httpx.AsyncClient, store: Store
) -> None:
    await load_examples(client, store)
    conversation = await start(client, store["agent"])
    turn = await say(client, store["agent"], conversation["id"], "What is your shipping policy?")
    assert tools_used(turn) == ["search_knowledge_base"]
    result = tool_results(turn)[0]
    assert result["found"] is True and result["passages"][0]["n"] == 1
    assert result["passages"][0]["source"] == "Shipping and delivery"
    assert reply_of(turn).endswith("[1]")


async def test_the_agent_says_so_when_the_articles_have_no_answer(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])  # no articles loaded
    turn = await say(client, store["agent"], conversation["id"], "What is your shipping policy?")
    assert tool_results(turn)[0]["found"] is False
    assert "teammate" in reply_of(turn) and "[" not in reply_of(turn)
