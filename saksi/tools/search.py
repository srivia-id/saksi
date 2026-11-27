"""``web_search`` tool.

Mock provider (Stage 0): returns local sample sources from
``saksi/mock_data/manifest.json`` -- no network, no cost, fully
deterministic. A query matches a source when any query keyword appears
in the source's keywords, title, or id; with no match, all sources are
returned so a mock run always has something to fetch.

Live providers (Stage 1): Keenable (sponsor credits) with a public web
search fallback. Both are stubs here on purpose -- they raise a clear
error instead of silently pretending to search.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .. import guardrails

MOCK_DATA_DIR = Path(__file__).resolve().parent.parent / "mock_data"

_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "how",
    "what", "why", "did", "do", "does", "over", "past", "year", "with",
    "from", "have", "has", "been", "are", "is", "was", "were", "by",
    "into", "about", "that", "this", "it", "its", "as", "at", "per",
}


def _load_manifest() -> list[dict]:
    manifest_path = MOCK_DATA_DIR / "manifest.json"
    with manifest_path.open(encoding="utf-8") as handle:
        return json.load(handle)["sources"]


def _keywords(text: str) -> set[str]:
    words = set(re.findall(r"[a-z0-9]+", text.lower()))
    return {w for w in words if w not in _STOPWORDS and len(w) > 2}


def search_mock(query: str) -> list[dict]:
    """Mock search: match local sample sources by keyword overlap."""
    sources = _load_manifest()
    query_words = _keywords(query)
    scored = []
    for source in sources:
        haystack = " ".join([
            source.get("id", ""),
            source.get("title", ""),
            " ".join(source.get("keywords", [])),
        ]).lower()
        haystack_words = _keywords(haystack)
        score = len(query_words & haystack_words)
        scored.append((score, source))
    matched = [s for score, s in sorted(scored, key=lambda x: -x[0]) if score > 0]
    results = matched or [s for _, s in scored]
    return [
        {
            "url": source["url"],
            "title": source["title"],
            "snippet": source.get("snippet", ""),
            "published_date": source.get("published_date", ""),
            "provider": "mock",
        }
        for source in results
    ]


def search_live_keenable(query: str, api_key: str | None = None) -> list[dict]:
    """Keenable search provider -- STUB (Stage 1).

    Raises NotImplementedError on purpose: the live path must never
    silently fall back to mock data.
    """
    raise NotImplementedError(
        "Keenable search is a Stage 1 stub: not implemented yet. "
        "Use --mock for the free local mode.")


def search_live_public(query: str) -> list[dict]:
    """Public web search fallback -- STUB (Stage 1)."""
    raise NotImplementedError(
        "Public web search fallback is a Stage 1 stub: not implemented yet. "
        "Use --mock for the free local mode.")


def search(query: str, *, mock: bool = True,
           api_key: str | None = None) -> list[dict]:
    """Search for sources about *query*.

    In mock mode (default) the local sample catalogue is searched.
    In live mode Keenable is tried first, then the public fallback.
    """
    if mock:
        return search_mock(query)
    try:
        return search_live_keenable(query, api_key=api_key)
    except NotImplementedError:
        return search_live_public(query)
