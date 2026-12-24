"""The knowledge base: chunking, embeddings and the example help articles."""

from sahayak.knowledge.embedder import (
    Embedder,
    EmbeddingUnavailable,
    LocalHashEmbedder,
    OpenAICompatEmbedder,
    build_embedder,
)

__all__ = [
    "Embedder",
    "EmbeddingUnavailable",
    "LocalHashEmbedder",
    "OpenAICompatEmbedder",
    "build_embedder",
]
