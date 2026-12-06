"""(Re)index the knowledge base:  python -m scripts.ingest_kb  [--query "سؤال"]"""
from __future__ import annotations

import argparse

from app.core.logging import setup_logging
from app.rag.retriever import get_kb


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--query", default="")
    args = p.parse_args()
    setup_logging("INFO")
    kb = get_kb()
    print("index:", kb.build())
    if args.query:
        for h in kb.search(args.query):
            print(f"\n[{h['score']}] {h['section']}\n{h['text'][:300]}")


if __name__ == "__main__":
    main()
