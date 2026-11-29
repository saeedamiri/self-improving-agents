"""DocumentCorpus - ingestion, chunking, and TF-IDF retrieval with citation
provenance (deliberately dependency-light, no embeddings/vector DB)."""

from __future__ import annotations

import pytest

from sia.documents import DocumentCorpus


def _write(path, text):
    path.write_text(text, encoding="utf-8")


def test_ingest_counts_chunks_and_paths(tmp_path):
    _write(tmp_path / "a.md", "# Title\n\nFirst paragraph about refunds.\n\nSecond paragraph about escalation.\n")
    _write(tmp_path / "b.txt", "Plain text file content here.\n")
    corpus = DocumentCorpus()
    added = corpus.ingest_dir(tmp_path)
    assert added == 3  # 2 paragraphs in a.md + 1 in b.txt
    assert corpus.chunk_count == 3
    assert set(corpus.ingested_paths) == {"a.md", "b.txt"}


def test_ingest_ignores_unsupported_extensions(tmp_path):
    _write(tmp_path / "notes.md", "relevant content\n")
    _write(tmp_path / "image.png", "not text, ignored")
    _write(tmp_path / "data.json", '{"ignored": true}')
    corpus = DocumentCorpus()
    corpus.ingest_dir(tmp_path)
    assert corpus.ingested_paths == ["notes.md"]


def test_ingest_missing_dir_raises(tmp_path):
    corpus = DocumentCorpus()
    with pytest.raises(NotADirectoryError):
        corpus.ingest_dir(tmp_path / "does-not-exist")


def test_heading_path_tracks_nesting(tmp_path):
    _write(
        tmp_path / "policy.md",
        "# Refund Policy\n\n## Small Refunds\n\nRefunds under 50 EUR are auto-approved.\n\n"
        "## Large Refunds\n\n### Manager Sign-off\n\nRefunds over 50 EUR need manager approval.\n",
    )
    corpus = DocumentCorpus()
    corpus.ingest_dir(tmp_path)
    results = corpus.search("manager approval", top_k=1)
    assert len(results) == 1
    assert results[0].heading_path == "Refund Policy > Large Refunds > Manager Sign-off"


def test_search_returns_relevant_passage_with_citation(tmp_path):
    _write(
        tmp_path / "policy.md",
        "# Refund Policy\n\nRefunds under 50 EUR are auto-approved without manager review.\n\n"
        "# Shipping Policy\n\nStandard shipping takes 3 to 5 business days.\n",
    )
    corpus = DocumentCorpus()
    corpus.ingest_dir(tmp_path)
    results = corpus.search("refund auto-approved", top_k=1)
    assert len(results) == 1
    top = results[0]
    assert "auto-approved" in top.text
    assert top.doc_path == "policy.md"
    assert top.line_start >= 1
    assert top.line_end >= top.line_start
    # citation is reproducible/checkable - a real file:line, not a vague pointer
    assert "policy.md:" in top.citation()


def test_search_ranks_more_relevant_passage_higher(tmp_path):
    _write(
        tmp_path / "doc.md",
        "# A\n\nThis paragraph mentions refund refund refund heavily.\n\n"
        "# B\n\nThis paragraph mentions refund only once, mostly about shipping.\n",
    )
    corpus = DocumentCorpus()
    corpus.ingest_dir(tmp_path)
    results = corpus.search("refund", top_k=2)
    assert len(results) == 2
    assert results[0].score >= results[1].score
    assert "heavily" in results[0].text


def test_search_no_match_returns_empty(tmp_path):
    _write(tmp_path / "doc.md", "# Topic\n\nSomething about shipping logistics.\n")
    corpus = DocumentCorpus()
    corpus.ingest_dir(tmp_path)
    assert corpus.search("nonexistent quantum blockchain") == []


def test_search_empty_corpus_returns_empty():
    corpus = DocumentCorpus()
    assert corpus.search("anything") == []


def test_ingest_accumulates_across_calls(tmp_path):
    dir_a = tmp_path / "a"
    dir_a.mkdir()
    _write(dir_a / "one.md", "content one\n")
    dir_b = tmp_path / "b"
    dir_b.mkdir()
    _write(dir_b / "two.md", "content two\n")
    corpus = DocumentCorpus()
    corpus.ingest_dir(dir_a)
    corpus.ingest_dir(dir_b)
    assert corpus.chunk_count == 2
    assert set(corpus.ingested_paths) == {"one.md", "two.md"}
