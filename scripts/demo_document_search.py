"""Document search demo: ingest a real document corpus and answer questions with
cited passages - src/sia/documents/store.py exercised end to end, no mocks.

This demo ingests this repository's own docs/ directory as a real, non-sensitive
markdown corpus. Swapping in any external corpus or adding a PDF extractor keeps
the retrieval contract identical.

Usage:
    uv run python scripts/demo_document_search.py
"""

from __future__ import annotations

from pathlib import Path

from sia.documents import DocumentCorpus

ROOT = Path(__file__).resolve().parents[1]

SAMPLE_QUERIES = [
    "what is the shared-token access lock",
    "why was the file-backed store chosen over Postgres",
    "what happens when a fix loop is exhausted",
    "how does egress guard prevent unauthorized network calls",
]


def main() -> int:
    corpus = DocumentCorpus()
    added = corpus.ingest_dir(ROOT / "docs", extensions={".md"})
    print(f"ingested {added} chunks from {len(corpus.ingested_paths)} files under docs/")
    print()

    for query in SAMPLE_QUERIES:
        print(f"=== query: {query!r} ===")
        results = corpus.search(query, top_k=2)
        if not results:
            print("  (no matching passages)")
        for r in results:
            snippet = r.text.strip().replace("\n", " ")
            snippet = snippet[:220] + ("..." if len(snippet) > 220 else "")
            print(f"  [{r.citation()}] score={r.score:.2f}")
            print(f"    {snippet}")
        print()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
