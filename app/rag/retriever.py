"""Knowledge base: markdown files -> chunks -> hybrid retrieval (BM25 + vectors, RRF fusion)."""
from __future__ import annotations

import logging
import threading
from pathlib import Path

from app.config import BASE_DIR, Settings, get_settings
from app.rag.bm25 import BM25
from app.rag.text import Chunk, chunk_markdown

log = logging.getLogger(__name__)


def kb_path(settings: Settings | None = None) -> Path:
    p = Path((settings or get_settings()).kb_dir)
    return p if p.is_absolute() else BASE_DIR / p


def load_chunks(kb_dir: Path) -> list[Chunk]:
    chunks: list[Chunk] = []
    for f in sorted(kb_dir.glob("*.md")):
        chunks.extend(chunk_markdown(f.read_text(encoding="utf-8"), source=f.name))
    return chunks


class KnowledgeBase:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self._lock = threading.Lock()
        self.chunks: list[Chunk] = []
        self.bm25: BM25 | None = None
        self.vector = None

    def build(self) -> dict:
        with self._lock:
            self.chunks = load_chunks(kb_path(self.settings))
            self.bm25 = BM25([c.text for c in self.chunks])
            stats = {"chunks": len(self.chunks), "vector": "disabled"}
            if self.settings.embedding_provider != "none":
                try:
                    from app.rag.vector import ChromaStore

                    if self.vector is None:
                        self.vector = ChromaStore(self.settings)
                    added, removed = self.vector.sync(self.chunks)
                    stats["vector"] = f"ok (+{added} / -{removed})"
                except Exception as e:  # degrade gracefully to keyword search
                    log.exception("vector index unavailable, using BM25 only")
                    self.vector = None
                    stats["vector"] = f"error: {e.__class__.__name__}"
            log.info("knowledge base indexed: %s", stats)
            return stats

    def search(self, query: str, k: int = 4) -> list[dict]:
        if self.bm25 is None:
            self.build()
        if not self.chunks:
            return []
        by_id = {c.id: c for c in self.chunks}
        rrf: dict[str, float] = {}

        scores = self.bm25.scores(query)  # type: ignore[union-attr]
        ranked = sorted(((s, c.id) for s, c in zip(scores, self.chunks) if s > 0), reverse=True)
        for rank, (_, cid) in enumerate(ranked[:10]):
            rrf[cid] = rrf.get(cid, 0) + 1 / (60 + rank)

        if self.vector is not None:
            try:
                for rank, (cid, dist) in enumerate(self.vector.query(query, k=10)):
                    if cid in by_id and dist < 0.8:
                        rrf[cid] = rrf.get(cid, 0) + 1 / (60 + rank)
            except Exception:
                log.exception("vector query failed")

        best = sorted(rrf.items(), key=lambda kv: kv[1], reverse=True)[:k]
        return [{"source": by_id[cid].source, "section": by_id[cid].heading, "text": by_id[cid].text,
                 "score": round(score, 4)} for cid, score in best]


_kb: KnowledgeBase | None = None


def get_kb() -> KnowledgeBase:
    global _kb
    if _kb is None:
        _kb = KnowledgeBase()
    return _kb


def set_kb(kb: KnowledgeBase | None) -> None:
    global _kb
    _kb = kb
