"""Keyless web search via DuckDuckGo Lite (no API key required).

Fragile by nature - if DDG changes markup or rate-limits, results degrade to an
ERROR string that the agent can see and adapt to. A proper search API (Tavily etc.)
can be swapped in behind the same tool name later.
"""

from __future__ import annotations

import html as html_module
import re
from urllib.parse import parse_qs, unquote, urlparse

import httpx

_UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    )
}
_LINK_RE = re.compile(r'<a[^>]+class="result-link"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.DOTALL)
_SNIPPET_RE = re.compile(r'<td[^>]*class="result-snippet"[^>]*>(.*?)</td>', re.DOTALL)


def _clean(fragment: str) -> str:
    text = re.sub(r"<[^>]+>", "", fragment)
    return html_module.unescape(text).strip()


def _resolve_url(href: str) -> str:
    if "/l/?" in href or "uddg=" in href:
        parsed = urlparse(href if href.startswith("http") else f"https:{href}")
        target = parse_qs(parsed.query).get("uddg", [None])[0]
        if target:
            return unquote(target)
    if href.startswith("//"):
        return f"https:{href}"
    return href


async def web_search(query: str, max_results: int = 5) -> str:
    try:
        async with httpx.AsyncClient(timeout=15, headers=_UA, follow_redirects=True) as client:
            resp = await client.get("https://lite.duckduckgo.com/lite/", params={"q": query})
            resp.raise_for_status()
    except Exception as err:  # noqa: BLE001 - surfaced to the model as a tool error
        return f"ERROR: web search failed: {type(err).__name__}: {err}"

    links = _LINK_RE.findall(resp.text)[:max_results]
    snippets = [_clean(s) for s in _SNIPPET_RE.findall(resp.text)]
    if not links:
        return "(no results found)"
    lines: list[str] = []
    for i, (raw_url, title_html) in enumerate(links):
        snippet = snippets[i] if i < len(snippets) else ""
        lines.append(f"{i + 1}. {_clean(title_html)}\n   URL: {_resolve_url(raw_url)}")
        if snippet:
            lines.append(f"   {snippet[:220]}")
    return "\n".join(lines)
