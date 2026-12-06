"""Arabic-aware tokenisation + markdown chunking."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from app.agent.safety import normalize

_STOP = set("""
في من على الى عن مع او ان انا انت هو هي احنا انتو هم ده دي دا كده ايه اي هل يا و ثم لو لما اللي الي التي الذي
بس كمان برضه عشان علشان ممكن عايز عايزه محتاج محتاجه عندكم عندكو فيه مفيش بتاع بتاعت the a an is are of to in for on and or
""".split())

_PREFIXES = ("وال", "بال", "كال", "فال", "لل", "ال")


def light_stem(tok: str) -> str:
    for p in _PREFIXES:
        if tok.startswith(p) and len(tok) - len(p) >= 2:
            return tok[len(p):]
    if tok.startswith("و") and len(tok) > 4:
        return tok[1:]
    return tok


def tokenize(text: str) -> list[str]:
    toks = normalize(text).split()
    return [light_stem(t) for t in toks if t not in _STOP and len(t) > 1]


@dataclass
class Chunk:
    text: str
    source: str
    heading: str = ""
    meta: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return hashlib.sha1(f"{self.source}|{self.heading}|{self.text}".encode()).hexdigest()[:16]


def chunk_markdown(text: str, source: str, max_chars: int = 900) -> list[Chunk]:
    """Split by headings; keep the heading path with each chunk; split long sections by paragraph."""
    chunks: list[Chunk] = []
    path: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        body = "\n".join(buf).strip()
        buf.clear()
        if not body:
            return
        heading = " > ".join(path)
        paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        cur = ""
        for p in paras:
            if cur and len(cur) + len(p) > max_chars:
                chunks.append(Chunk(text=f"{heading}\n{cur}".strip(), source=source, heading=heading))
                cur = p
            else:
                cur = f"{cur}\n\n{p}" if cur else p
        if cur:
            chunks.append(Chunk(text=f"{heading}\n{cur}".strip(), source=source, heading=heading))

    for line in text.splitlines():
        m = re.match(r"^(#{1,4})\s+(.*)$", line)
        if m:
            flush()
            level = len(m.group(1))
            path[:] = path[: level - 1] + [m.group(2).strip()]
        else:
            buf.append(line)
    flush()
    return chunks
