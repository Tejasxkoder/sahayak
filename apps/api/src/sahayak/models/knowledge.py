from __future__ import annotations

import uuid

from sqlalchemy import DDL, ForeignKey, Index, Integer, String, Text, UniqueConstraint, Uuid, event
from sqlalchemy.orm import Mapped, mapped_column

from sahayak.db.base import Base, CreatedAtMixin, IdMixin, UpdatedAtMixin
from sahayak.db.vector import Embedding


class KnowledgeDocument(IdMixin, CreatedAtMixin, UpdatedAtMixin, Base):
    """One help article the agent may quote. The full text is kept so it can be edited and
    re-chunked later."""

    __tablename__ = "knowledge_documents"
    __table_args__ = (
        UniqueConstraint("workspace_id", "title", name="uq_knowledge_documents_title"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(160))
    source: Mapped[str | None] = mapped_column(String(200))  # where it came from, shown as is
    content: Mapped[str] = mapped_column(Text)


class KnowledgeChunk(IdMixin, CreatedAtMixin, Base):
    """A passage of a document with its embedding. Search works on chunks, so a citation can
    point at the section that answered, not only at the article."""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "position", name="uq_knowledge_chunks_position"),
        Index("ix_knowledge_chunks_workspace_model", "workspace_id", "embedding_model"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("knowledge_documents.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    heading: Mapped[str | None] = mapped_column(String(160))
    text: Mapped[str] = mapped_column(Text)
    # Never loaded with the row: nothing but search needs the numbers.
    embedding: Mapped[list[float]] = mapped_column(Embedding, deferred=True)
    # Which model made the vector. Vectors from different models cannot be compared, so search
    # only looks at chunks made by the model that is configured now.
    embedding_model: Mapped[str] = mapped_column(String(80))


# Nearest-neighbour index. On Postgres it is an HNSW index on cosine distance. SQLite gets a plain
# index it never uses, which keeps the migration and the models identical on both.
Index(
    "ix_knowledge_chunks_embedding",
    KnowledgeChunk.embedding,
    postgresql_using="hnsw",
    postgresql_ops={"embedding": "vector_cosine_ops"},
)

# create_all (used by the tests) does not run migrations, so it enables the extension itself.
event.listen(
    KnowledgeChunk.__table__,
    "before_create",
    DDL("CREATE EXTENSION IF NOT EXISTS vector").execute_if(dialect="postgresql"),
)
