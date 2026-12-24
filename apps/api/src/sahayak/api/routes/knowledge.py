from __future__ import annotations

import uuid

from fastapi import APIRouter, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.api.deps import AdminDep, EmbedderDep, SessionDep, ViewerDep
from sahayak.knowledge import Embedder
from sahayak.schemas.knowledge import (
    ChunkOut,
    DocumentDetail,
    DocumentIn,
    DocumentOut,
    DocumentPatch,
    ExamplesOut,
    PassageOut,
    ReindexOut,
    SearchIn,
    SearchOut,
    document_out,
)
from sahayak.schemas.page import Page
from sahayak.services import knowledge as kb
from sahayak.services.workspace import get_workspace

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


async def _detail(
    session: AsyncSession, workspace_id: uuid.UUID, document_id: uuid.UUID, embedder: Embedder
) -> DocumentDetail:
    row, chunks = await kb.get_document(session, workspace_id, document_id, embedder)
    return DocumentDetail(
        **document_out(row).model_dump(),
        content=row.document.content,
        passages=[ChunkOut(position=c.position, heading=c.heading, text=c.text) for c in chunks],
    )


@router.get("/documents", response_model=Page[DocumentOut], summary="Help articles, A to Z")
async def list_documents(
    principal: ViewerDep,
    session: SessionDep,
    embedder: EmbedderDep,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> Page[DocumentOut]:
    rows, total = await kb.list_documents(
        session, principal.workspace_id, embedder, limit=limit, offset=offset
    )
    return Page(items=[document_out(r) for r in rows], total=total, limit=limit, offset=offset)


@router.post(
    "/documents",
    response_model=DocumentDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Add an article. It is cut into passages and embedded",
)
async def create_document(
    body: DocumentIn, principal: AdminDep, session: SessionDep, embedder: EmbedderDep
) -> DocumentDetail:
    workspace = await get_workspace(session, principal.workspace_id)
    document = await kb.create_document(
        session,
        workspace,
        embedder,
        title=body.title,
        content=body.content,
        source=body.source,
        actor=principal.actor,
    )
    await session.commit()
    return await _detail(session, principal.workspace_id, document.id, embedder)


@router.get("/documents/{document_id}", response_model=DocumentDetail, summary="One article")
async def read_document(
    document_id: uuid.UUID, principal: ViewerDep, session: SessionDep, embedder: EmbedderDep
) -> DocumentDetail:
    return await _detail(session, principal.workspace_id, document_id, embedder)


@router.patch(
    "/documents/{document_id}",
    response_model=DocumentDetail,
    summary="Change an article. A new title or text is embedded again",
)
async def update_document(
    document_id: uuid.UUID,
    body: DocumentPatch,
    principal: AdminDep,
    session: SessionDep,
    embedder: EmbedderDep,
) -> DocumentDetail:
    workspace = await get_workspace(session, principal.workspace_id)
    await kb.update_document(
        session,
        workspace,
        embedder,
        document_id,
        title=body.title,
        content=body.content,
        source=body.source,
        source_given="source" in body.model_fields_set,
        actor=principal.actor,
    )
    await session.commit()
    return await _detail(session, principal.workspace_id, document_id, embedder)


@router.delete(
    "/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an article and its passages",
)
async def delete_document(
    document_id: uuid.UUID, principal: AdminDep, session: SessionDep
) -> Response:
    workspace = await get_workspace(session, principal.workspace_id)
    await kb.delete_document(session, workspace, document_id, actor=principal.actor)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/search", response_model=SearchOut, summary="Find the passages that answer a question"
)
async def search(
    body: SearchIn, principal: ViewerDep, session: SessionDep, embedder: EmbedderDep
) -> SearchOut:
    result = await kb.search(
        session, principal.workspace_id, embedder, body.query, limit=body.limit
    )
    return SearchOut(
        query=body.query,
        embedding_model=result.embedding_model,
        stale_chunks=result.stale_chunks,
        results=[
            PassageOut(
                document_id=p.document_id,
                title=p.title,
                heading=p.heading,
                text=p.text,
                score=p.score,
            )
            for p in result.passages
        ],
    )


@router.post(
    "/reindex",
    response_model=ReindexOut,
    summary="Embed again the passages made by a different embedder",
)
async def reindex(principal: AdminDep, session: SessionDep, embedder: EmbedderDep) -> ReindexOut:
    workspace = await get_workspace(session, principal.workspace_id)
    count = await kb.reindex(session, workspace, embedder, actor=principal.actor)
    await session.commit()
    return ReindexOut(reindexed=count, embedding_model=embedder.name)


@router.post(
    "/examples",
    response_model=ExamplesOut,
    status_code=status.HTTP_201_CREATED,
    summary="Add the StyleNest example help articles that are not there yet",
)
async def load_examples(
    principal: AdminDep, session: SessionDep, embedder: EmbedderDep
) -> ExamplesOut:
    workspace = await get_workspace(session, principal.workspace_id)
    added, skipped = await kb.load_examples(session, workspace, embedder, actor=principal.actor)
    await session.commit()
    return ExamplesOut(added=added, skipped=skipped)
