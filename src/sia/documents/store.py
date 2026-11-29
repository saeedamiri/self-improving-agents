"""Document ingestion & retrieval: paragraph-chunked RAG foundation with
citation provenance.

Deliberately dependency-light: TF-IDF-weighted relevance scoring over
paragraph-level chunks, not embeddings or a vector database (no extra runtime
dependency; a real embedding backend can sit behind the same retrieval contract
later without changing any caller). Every result carries real provenance
(source file, line range, nearest markdown heading) so citations resolve to
exact passages.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

_WORD_RE = re.compile(r"[a-zA-Z0-9']+")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)")
_SUPPORTED_SUFFIXES = {".txt", ".md"}


def _tokenize(text: str) -> list[str]:
    return [w.lower() for w in _WORD_RE.findall(text)]


@dataclass
class Chunk:
    """One retrievable unit: a paragraph/section, with full provenance."""

    doc_path: str
    heading_path: str
    line_start: int
    line_end: int
    text: str


def _split_into_chunks(path: Path, root: Path) -> list[Chunk]:
    """Splits a text/markdown file into paragraph-level chunks, tracking the
    nearest enclosing markdown heading path ("## Foo > ### Bar") and the
    exact line range - both required for a real citation, not just "found a
    match somewhere in this file"."""
    rel = str(path.relative_to(root)).replace("\\", "/")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    chunks: list[Chunk] = []
    heading_stack: list[tuple[int, str]] = []
    buf: list[str] = []
    buf_start = 1

    def flush(end_line: int) -> None:
        nonlocal buf
        text = "\n".join(buf).strip()
        if text:
            heading_path = " > ".join(h for _, h in heading_stack)
            chunks.append(Chunk(rel, heading_path, buf_start, end_line, text))
        buf = []

    for i, line in enumerate(lines, start=1):
        heading_match = _HEADING_RE.match(line)
        if heading_match:
            flush(i - 1)
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()
            heading_stack = [h for h in heading_stack if h[0] < level]
            heading_stack.append((level, title))
            buf_start = i + 1
            continue
        if line.strip() == "":
            flush(i - 1)
            buf_start = i + 1
            continue
        if not buf:
            buf_start = i
        buf.append(line)
    flush(len(lines))
    return chunks


@dataclass
class SearchResult:
    doc_path: str
    heading_path: str
    line_start: int
    line_end: int
    text: str
    score: float

    def citation(self) -> str:
        loc = f"{self.doc_path}:{self.line_start}-{self.line_end}"
        return f"{loc} ({self.heading_path})" if self.heading_path else loc


class DocumentCorpus:
    """Ingests a directory of .txt/.md files into paragraph-level chunks and
    answers queries with TF-IDF-ranked, cited passages.

    No embeddings, no vector DB, by design (see module docstring). Swap the
    body of `search()` for a real embedding backend later without touching
    any caller - the contract (query -> ranked, cited SearchResults) stays
    the same either way.
    """

    def __init__(self) -> None:
        self._chunks: list[Chunk] = []
        self._doc_freq: Counter[str] = Counter()  # chunks containing each term
        self._ingested_paths: list[str] = []

    def ingest_dir(self, root: str | Path, *, extensions: set[str] | None = None) -> int:
        """Ingests every supported file under `root`. Returns chunks added.
        Safe to call more than once (e.g. to add several corpora) - state
        accumulates rather than resets."""
        root = Path(root)
        if not root.is_dir():
            raise NotADirectoryError(f"not a directory: {root}")
        exts = extensions or _SUPPORTED_SUFFIXES
        added = 0
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in exts:
                continue
            file_chunks = _split_into_chunks(path, root)
            for chunk in file_chunks:
                self._chunks.append(chunk)
                for term in set(_tokenize(chunk.text)):
                    self._doc_freq[term] += 1
                added += 1
            self._ingested_paths.append(str(path.relative_to(root)))
        return added

    @property
    def chunk_count(self) -> int:
        return len(self._chunks)

    @property
    def ingested_paths(self) -> list[str]:
        return list(self._ingested_paths)

    def search(self, query: str, top_k: int = 5) -> list[SearchResult]:
        if not self._chunks:
            return []
        q_terms = _tokenize(query)
        if not q_terms:
            return []
        n_docs = len(self._chunks)
        idf = {
            t: math.log((n_docs + 1) / (self._doc_freq.get(t, 0) + 1)) + 1.0
            for t in set(q_terms)
        }
        scored: list[tuple[float, Chunk]] = []
        for chunk in self._chunks:
            tf = Counter(_tokenize(chunk.text))
            if not tf:
                continue
            score = sum(tf.get(t, 0) * idf[t] for t in q_terms)
            if score > 0:
                scored.append((score, chunk))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [
            SearchResult(c.doc_path, c.heading_path, c.line_start, c.line_end, c.text, score)
            for score, c in scored[:top_k]
        ]
