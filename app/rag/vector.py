"""Vector store (ChromaDB, persistent) with pluggable embeddings (fastembed local / OpenAI).

Indexing is incremental: chunk ids are content hashes, so only new/changed chunks are embedded.
"""
from __future__ import annotations

import logging
from pathlib import Path

from app.config import BASE_DIR, Settings
from app.rag.text import Chunk

log = logging.getLogger(__name__)


class Embedder:
    def __init__(self, settings: Settings):
        self.provider = settings.embedding_provider
        self.model = settings.embedding_model
        if self.provider == "fastembed":
            import os

            from fastembed import TextEmbedding

            # Keep the model inside the project (data/models) instead of the OS temp folder,
            # which Windows cleans up, forcing a ~220MB re-download.
            cache_dir = os.getenv("FASTEMBED_CACHE_PATH") or str(BASE_DIR / "data" / "models")
            self._fe = TextEmbedding(model_name=self.model, cache_dir=cache_dir)
        elif self.provider == "openai":
            import openai

            self._oa = openai.OpenAI(api_key=settings.openai_api_key or None)
            if not self.model.startswith("text-embedding"):
                self.model = "text-embedding-3-small"

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self.provider == "fastembed":
            return [list(map(float, v)) for v in self._fe.embed(texts)]
        resp = self._oa.embeddings.create(model=self.model, input=texts)
        return [d.embedding for d in resp.data]


class ChromaStore:
    def __init__(self, settings: Settings, collection: str = "clinic_kb"):
        import chromadb

        path = Path(settings.chroma_dir)
        if not path.is_absolute():
            path = BASE_DIR / path
        path.mkdir(parents=True, exist_ok=True)
        self.client = chromadb.PersistentClient(path=str(path))
        safe_model = "".join(c if c.isalnum() else "_" for c in settings.embedding_model)[-40:]
        self.col = self.client.get_or_create_collection(f"{collection}_{safe_model}",
                                                        metadata={"hnsw:space": "cosine"})
        self.embedder = Embedder(settings)

    def sync(self, chunks: list[Chunk]) -> tuple[int, int]:
        wanted = {c.id: c for c in chunks}
        existing = set(self.col.get(include=[])["ids"])
        to_add = [c for cid, c in wanted.items() if cid not in existing]
        to_del = [cid for cid in existing if cid not in wanted]
        if to_del:
            self.col.delete(ids=to_del)
        if to_add:
            self.col.add(ids=[c.id for c in to_add], documents=[c.text for c in to_add],
                         embeddings=self.embedder.embed([c.text for c in to_add]),
                         metadatas=[{"source": c.source, "heading": c.heading} for c in to_add])
        return len(to_add), len(to_del)

    def query(self, text: str, k: int = 5) -> list[tuple[str, float]]:
        if self.col.count() == 0:
            return []
        res = self.col.query(query_embeddings=self.embedder.embed([text]), n_results=min(k, self.col.count()))
        return list(zip(res["ids"][0], res["distances"][0]))
