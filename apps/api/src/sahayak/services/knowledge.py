"""The knowledge base: ingesting articles and finding the passages that answer a question.

How search works, in three steps:

1. The question is embedded and the 20 nearest chunks are taken. On Postgres that is one query
   on the pgvector HNSW index. On SQLite (development and tests) the vectors are compared in
   Python, which is fine for a few hundred chunks.
2. Those 20 are ranked again by combining the vector order with how many of the question's own
   words the chunk contains, so a chunk that merely sounds similar does not beat one that says it.
3. A chunk is kept only if it clears a bar: a vector close enough to the question, or enough of
   the question's words in the text. When nothing clears it the answer is "nothing found", and the
   agent says so instead of guessing.

Only chunks made by the embedder that is configured now are searched, because vectors from
different models cannot be compared. After changing the embedder, call ``reindex``.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import Uuid, bindparam, case, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.core.errors import Conflict, NotFound, Unprocessable
from sahayak.db.vector import to_vector_text
from sahayak.knowledge.chunker import Piece, chunk_markdown
from sahayak.knowledge.embedder import Embedder, dot
from sahayak.knowledge.examples import EXAMPLE_ARTICLES, Article
from sahayak.knowledge.text import terms
from sahayak.models import KnowledgeChunk, KnowledgeDocument, Workspace
from sahayak.services import audit
from sahayak.services.audit import Actor

log = logging.getLogger(__name__)

MAX_DOCUMENTS = 100  # per workspace, so one store cannot fill the database with embeddings
CANDIDATES = 20
PER_DOCUMENT = 2  # one article cannot fill every slot
MIN_OVERLAP = 0.6  # share of the question's words a chunk must contain to count without a vector


@dataclass(frozen=True, slots=True)
class DocumentRow:
    document: KnowledgeDocument
    chunks: int
    stale_chunks: int  # made by another embedder, so search cannot see them until a reindex


@dataclass(frozen=True, slots=True)
class ChunkView:
    position: int
    heading: str | None
    text: str


@dataclass(frozen=True, slots=True)
class Passage:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    title: str
    heading: str | None
    text: str
    score: float  # cosine similarity to the question, 0 to 1


@dataclass(frozen=True, slots=True)
class SearchResult:
    passages: list[Passage]
    embedding_model: str
    stale_chunks: int


def embedding_text(title: str, heading: str | None, body: str) -> str:
    """What gets embedded: the passage with its article and section, so it keeps its context."""
    return "\n".join(part for part in (title, heading, body) if part)


# ---- writing ------------------------------------------------------------------------------


def _rows_for(
    workspace: Workspace,
    document_id: uuid.UUID,
    pieces: list[Piece],
    vectors: list[list[float]],
    model: str,
) -> list[KnowledgeChunk]:
    return [
        KnowledgeChunk(
            workspace_id=workspace.id,
            document_id=document_id,
            position=position,
            heading=piece.heading,
            text=piece.text,
            embedding=vector,
            embedding_model=model,
        )
        for position, (piece, vector) in enumerate(zip(pieces, vectors, strict=True))
    ]


async def _embed(
    embedder: Embedder, title: str, content: str
) -> tuple[list[Piece], list[list[float]]]:
    pieces = chunk_markdown(content)
    if not pieces:
        raise Unprocessable("The article has no text to search", code="document_empty")
    vectors = await embedder.embed([embedding_text(title, p.heading, p.text) for p in pieces])
    return pieces, vectors


async def _title_taken(
    session: AsyncSession, workspace_id: uuid.UUID, title: str, *, except_id: uuid.UUID | None
) -> bool:
    query = select(KnowledgeDocument.id).where(
        KnowledgeDocument.workspace_id == workspace_id, KnowledgeDocument.title == title
    )
    if except_id is not None:
        query = query.where(KnowledgeDocument.id != except_id)
    return await session.scalar(query) is not None


async def _insert(
    session: AsyncSession,
    workspace: Workspace,
    embedder: Embedder,
    *,
    title: str,
    content: str,
    source: str | None,
) -> KnowledgeDocument:
    title, content = title.strip(), content.strip()
    count = await session.scalar(
        select(func.count())
        .select_from(KnowledgeDocument)
        .where(KnowledgeDocument.workspace_id == workspace.id)
    )
    if (count or 0) >= MAX_DOCUMENTS:
        raise Unprocessable(
            f"A workspace can hold {MAX_DOCUMENTS} articles. Delete one first.",
            code="too_many_documents",
        )
    if await _title_taken(session, workspace.id, title, except_id=None):
        raise Conflict("An article with this title already exists", code="document_exists")
    pieces, vectors = await _embed(embedder, title, content)  # before saving anything
    document = KnowledgeDocument(
        workspace_id=workspace.id, title=title, content=content, source=source or None
    )
    session.add(document)
    await session.flush()
    session.add_all(_rows_for(workspace, document.id, pieces, vectors, embedder.name))
    await session.flush()
    return document


async def create_document(
    session: AsyncSession,
    workspace: Workspace,
    embedder: Embedder,
    *,
    title: str,
    content: str,
    source: str | None,
    actor: Actor,
) -> KnowledgeDocument:
    document = await _insert(
        session, workspace, embedder, title=title, content=content, source=source
    )
    audit.record(
        session,
        workspace.id,
        actor,
        "knowledge.created",
        f"{actor.label} added the article '{document.title}'",
        target_type="knowledge_document",
        target_id=document.id,
        details={"title": document.title, "characters": len(document.content)},
    )
    return document


async def get_document_model(
    session: AsyncSession, workspace_id: uuid.UUID, document_id: uuid.UUID
) -> KnowledgeDocument:
    document = await session.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.workspace_id == workspace_id, KnowledgeDocument.id == document_id
        )
    )
    if document is None:
        raise NotFound("Article not found", code="document_not_found")
    return document


async def update_document(
    session: AsyncSession,
    workspace: Workspace,
    embedder: Embedder,
    document_id: uuid.UUID,
    *,
    title: str | None,
    content: str | None,
    source: str | None,
    source_given: bool,
    actor: Actor,
) -> KnowledgeDocument:
    document = await get_document_model(session, workspace.id, document_id)
    new_title = title.strip() if title is not None else document.title
    new_content = content.strip() if content is not None else document.content
    if new_title != document.title and await _title_taken(
        session, workspace.id, new_title, except_id=document.id
    ):
        raise Conflict("An article with this title already exists", code="document_exists")

    if new_title != document.title or new_content != document.content:
        pieces, vectors = await _embed(embedder, new_title, new_content)
        await session.execute(
            delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id)
        )
        document.title, document.content = new_title, new_content
        session.add_all(_rows_for(workspace, document.id, pieces, vectors, embedder.name))
    if source_given:
        document.source = source or None
    await session.flush()
    audit.record(
        session,
        workspace.id,
        actor,
        "knowledge.updated",
        f"{actor.label} changed the article '{document.title}'",
        target_type="knowledge_document",
        target_id=document.id,
        details={"title": document.title},
    )
    return document


async def delete_document(
    session: AsyncSession, workspace: Workspace, document_id: uuid.UUID, *, actor: Actor
) -> None:
    document = await get_document_model(session, workspace.id, document_id)
    title = document.title
    # Chunks first: SQLite does not enforce the cascade unless it is told to.
    await session.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id))
    await session.delete(document)
    audit.record(
        session,
        workspace.id,
        actor,
        "knowledge.deleted",
        f"{actor.label} deleted the article '{title}'",
        target_type="knowledge_document",
        target_id=document_id,
        details={"title": title},
    )


async def reindex(
    session: AsyncSession, workspace: Workspace, embedder: Embedder, *, actor: Actor
) -> int:
    """Embed again every chunk that was made by a different embedder. Returns how many."""
    rows = (
        await session.execute(
            select(KnowledgeChunk, KnowledgeDocument.title)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
            .where(
                KnowledgeChunk.workspace_id == workspace.id,
                KnowledgeChunk.embedding_model != embedder.name,
            )
            .order_by(KnowledgeChunk.document_id, KnowledgeChunk.position)
        )
    ).all()
    if rows:
        vectors = await embedder.embed([embedding_text(t, c.heading, c.text) for c, t in rows])
        for (chunk, _), vector in zip(rows, vectors, strict=True):
            chunk.embedding = vector
            chunk.embedding_model = embedder.name
        audit.record(
            session,
            workspace.id,
            actor,
            "knowledge.reindexed",
            f"{actor.label} re-embedded {len(rows)} passages with {embedder.name}",
            target_type="workspace",
            target_id=workspace.id,
            details={"chunks": len(rows), "embedding_model": embedder.name},
        )
    return len(rows)


async def load_examples(
    session: AsyncSession,
    workspace: Workspace,
    embedder: Embedder,
    *,
    actor: Actor,
    articles: tuple[Article, ...] = EXAMPLE_ARTICLES,
) -> tuple[int, int]:
    """Add the StyleNest help articles that are not there yet. Returns (added, skipped)."""
    added = 0
    for article in articles:
        if await _title_taken(session, workspace.id, article.title, except_id=None):
            continue
        await _insert(
            session,
            workspace,
            embedder,
            title=article.title,
            content=article.content,
            source=article.source,
        )
        added += 1
    if added:
        audit.record(
            session,
            workspace.id,
            actor,
            "knowledge.examples_loaded",
            f"{actor.label} added {added} example help articles",
            target_type="workspace",
            target_id=workspace.id,
            details={"added": added},
        )
    return added, len(articles) - added


# ---- reading ------------------------------------------------------------------------------


async def list_documents(
    session: AsyncSession, workspace_id: uuid.UUID, embedder: Embedder, *, limit: int, offset: int
) -> tuple[list[DocumentRow], int]:
    total = await session.scalar(
        select(func.count())
        .select_from(KnowledgeDocument)
        .where(KnowledgeDocument.workspace_id == workspace_id)
    )
    stale = func.coalesce(
        func.sum(case((KnowledgeChunk.embedding_model != embedder.name, 1), else_=0)), 0
    )
    rows = await session.execute(
        select(KnowledgeDocument, func.count(KnowledgeChunk.id), stale)
        .outerjoin(KnowledgeChunk, KnowledgeChunk.document_id == KnowledgeDocument.id)
        .where(KnowledgeDocument.workspace_id == workspace_id)
        .group_by(KnowledgeDocument.id)
        .order_by(KnowledgeDocument.title)
        .limit(limit)
        .offset(offset)
    )
    return [DocumentRow(d, int(n), int(s)) for d, n, s in rows.all()], total or 0


async def get_document(
    session: AsyncSession, workspace_id: uuid.UUID, document_id: uuid.UUID, embedder: Embedder
) -> tuple[DocumentRow, list[ChunkView]]:
    document = await get_document_model(session, workspace_id, document_id)
    chunks = (
        await session.execute(
            select(
                KnowledgeChunk.position,
                KnowledgeChunk.heading,
                KnowledgeChunk.text,
                KnowledgeChunk.embedding_model,
            )
            .where(KnowledgeChunk.document_id == document.id)
            .order_by(KnowledgeChunk.position)
        )
    ).all()
    stale = sum(1 for c in chunks if c.embedding_model != embedder.name)
    views = [ChunkView(c.position, c.heading, c.text) for c in chunks]
    return DocumentRow(document, len(chunks), stale), views


async def _nearest(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    model: str,
    vector: list[float],
    count: int,
) -> list[tuple[uuid.UUID, float]]:
    """The ids of the chunks closest to the vector, with their cosine similarity."""
    if session.get_bind().dialect.name == "postgresql":
        statement = text(
            "SELECT id, 1 - (embedding <=> CAST(CAST(:q AS text) AS vector)) AS similarity "
            "FROM knowledge_chunks "
            "WHERE workspace_id = :workspace AND embedding_model = :model "
            "ORDER BY embedding <=> CAST(CAST(:q AS text) AS vector) LIMIT :k"
        ).bindparams(bindparam("workspace", type_=Uuid()))
        rows = await session.execute(
            statement,
            {"q": to_vector_text(vector), "workspace": workspace_id, "model": model, "k": count},
        )
        return [(row.id, float(row.similarity)) for row in rows]
    stored = await session.execute(
        select(KnowledgeChunk.id, KnowledgeChunk.embedding).where(
            KnowledgeChunk.workspace_id == workspace_id, KnowledgeChunk.embedding_model == model
        )
    )
    scored = [(chunk_id, dot(vector, other)) for chunk_id, other in stored.all()]
    return sorted(scored, key=lambda pair: pair[1], reverse=True)[:count]


async def search(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    embedder: Embedder,
    query: str,
    *,
    limit: int = 4,
) -> SearchResult:
    query = query.strip()
    stale = (
        await session.scalar(
            select(func.count())
            .select_from(KnowledgeChunk)
            .where(
                KnowledgeChunk.workspace_id == workspace_id,
                KnowledgeChunk.embedding_model != embedder.name,
            )
        )
        or 0
    )
    (vector,) = await embedder.embed([query])
    nearest = await _nearest(session, workspace_id, embedder.name, vector, CANDIDATES)
    if not nearest:
        if stale:
            log.warning("knowledge search found no current vectors; %s are stale", stale)
        return SearchResult([], embedder.name, stale)

    similarity = dict(nearest)
    rows = await session.execute(
        select(KnowledgeChunk, KnowledgeDocument.title)
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
        .where(KnowledgeChunk.id.in_(list(similarity)))
    )
    by_id = {chunk.id: (chunk, title) for chunk, title in rows.all()}

    # How much of the question the chunk contains. A word in the article's title or section
    # heading counts for more than a word somewhere in the text.
    wanted = set(terms(query))
    overlap: dict[uuid.UUID, float] = {}
    for chunk_id, (chunk, title) in by_id.items():
        in_heading = set(terms(f"{title} {chunk.heading or ''}"))
        in_text = set(terms(chunk.text))
        points = sum(5 if t in in_heading else 3 if t in in_text else 0 for t in wanted)
        overlap[chunk_id] = points / (5 * len(wanted)) if wanted else 0.0

    # Reciprocal rank fusion: a chunk near the top of both orders wins.
    vector_rank = {cid: rank for rank, (cid, _) in enumerate(nearest)}
    by_overlap = sorted(by_id, key=lambda cid: overlap[cid], reverse=True)
    lexical_rank = {cid: rank for rank, cid in enumerate(by_overlap)}
    fused = sorted(
        by_id,
        key=lambda cid: -(1 / (60 + vector_rank[cid]) + 1 / (60 + lexical_rank[cid])),
    )

    passages: list[Passage] = []
    taken: dict[uuid.UUID, int] = {}
    for chunk_id in fused:
        chunk, title = by_id[chunk_id]
        close_enough = similarity[chunk_id] >= embedder.min_similarity
        if not (close_enough or overlap[chunk_id] >= MIN_OVERLAP):
            continue
        if taken.get(chunk.document_id, 0) >= PER_DOCUMENT:
            continue
        taken[chunk.document_id] = taken.get(chunk.document_id, 0) + 1
        passages.append(
            Passage(
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                title=title,
                heading=chunk.heading,
                text=chunk.text,
                score=round(max(0.0, min(1.0, similarity[chunk_id])), 3),
            )
        )
        if len(passages) == limit:
            break
    return SearchResult(passages, embedder.name, stale)
