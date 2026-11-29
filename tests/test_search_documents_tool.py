"""WP-17: the search_documents tool, wired into ToolExecutor mirroring
web_search's exact opt-in shape (allow_web / document_corpus). Uses
LocalSandbox, no Docker needed - matches tests/test_tools_v2.py's
convention."""

from __future__ import annotations

from sia.documents import DocumentCorpus
from sia.sandbox.local import LocalSandbox
from sia.tools import ToolExecutor


async def _executor(tmp_path, *, corpus: DocumentCorpus | None = None):
    box = LocalSandbox(tmp_path)
    await box.setup()
    return ToolExecutor(box, document_corpus=corpus)


async def test_denied_without_a_configured_corpus(tmp_path):
    tools = await _executor(tmp_path)
    result = await tools.execute("search_documents", {"query": "refund policy"})
    assert result.ok is False
    assert "no document corpus" in (result.denial or "")


async def test_not_advertised_in_specs_without_a_corpus(tmp_path):
    tools = await _executor(tmp_path)
    assert "search_documents" not in tools.specs


async def test_advertised_in_specs_when_corpus_configured(tmp_path):
    corpus = DocumentCorpus()
    tools = await _executor(tmp_path, corpus=corpus)
    assert "search_documents" in tools.specs


async def test_search_returns_cited_passage(tmp_path):
    docs_dir = tmp_path / "docs_src"
    docs_dir.mkdir()
    (docs_dir / "policy.md").write_text(
        "# Refund Policy\n\nRefunds under 50 EUR are auto-approved without manager review.\n",
        encoding="utf-8",
    )
    corpus = DocumentCorpus()
    corpus.ingest_dir(docs_dir)

    tools = await _executor(tmp_path / "workspace", corpus=corpus)
    result = await tools.execute("search_documents", {"query": "refund auto-approved"})
    assert result.ok is True
    assert "policy.md:" in result.stdout
    assert "auto-approved" in result.stdout


async def test_no_match_is_ok_not_an_error(tmp_path):
    docs_dir = tmp_path / "docs_src"
    docs_dir.mkdir()
    (docs_dir / "policy.md").write_text("# Shipping\n\nStandard shipping only.\n", encoding="utf-8")
    corpus = DocumentCorpus()
    corpus.ingest_dir(docs_dir)

    tools = await _executor(tmp_path / "workspace", corpus=corpus)
    result = await tools.execute("search_documents", {"query": "quantum blockchain nonsense"})
    assert result.ok is True
    assert "no matching passages" in result.stdout
