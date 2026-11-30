"""``web_search`` tool.

Providers (live mode, Stage 1):

1. **Keenable (primary).** The T3 sponsor's search API. It is keyless
   by default: ``GET /v1/search/public`` needs only an
   ``X-Keenable-Title`` header naming the application, costs nothing,
   and is rate-limited per IP. When ``KEENABLE_API_KEY`` is set in the
   environment, the keyed ``/v1/search`` endpoint is used instead (same
   shape, higher limits). Results carry ranked URLs, titles, a snippet
   of page text, and a publication date. No third-party SDK is used:
   the endpoint is called directly with the standard library.
2. **DuckDuckGo Lite (fallback).** Keyless HTML search, parsed with the
   standard-library HTML parser. Used only when Keenable fails.

Mock provider (Stage 0): returns local sample sources from
``saksi/mock_data/manifest.json`` -- no network, no cost, fully
deterministic. A query matches a source when any query keyword appears
in the source's keywords, title, or id; with no match, all sources are
returned so a mock run always has something to fetch.

A search that fails everywhere returns ``[]`` instead of raising: the
agent loop records the miss in its trace and keeps going with whatever
sources it already has (including its seeded official pages).
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

from .. import guardrails

MOCK_DATA_DIR = Path(__file__).resolve().parent.parent / "mock_data"

KEENABLE_BASE_URL = "https://api.keenable.ai"
KEENABLE_APP_TITLE = "SAKSI"
KEENABLE_TIMEOUT_S = 20
KEENABLE_MAX_RESULTS = 5
KEENABLE_SNIPPET_CHARS = 1000

DDG_LITE_URL = "https://lite.duckduckgo.com/lite/"
DDG_HTML_URL = "https://html.duckduckgo.com/html/"
DDG_TIMEOUT_S = 20

USER_AGENT = "SAKSI/0.1 (research agent; Agentware Hackathon 2026, Track T3)"

_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "how",
    "what", "why", "did", "do", "does", "over", "past", "year", "with",
    "from", "have", "has", "been", "are", "is", "was", "were", "by",
    "into", "about", "that", "this", "it", "its", "as", "at", "per",
}


class SearchError(RuntimeError):
    """A search provider failed (network, HTTP error, bad response)."""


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


# --- Keenable (primary live provider) --------------------------------------

def _keenable_get(params: dict, api_key: str | None) -> dict:
    """One GET against the Keenable search API (keyed or public)."""
    if api_key:
        path = "/v1/search"
        headers = {"X-API-Key": api_key, "User-Agent": USER_AGENT}
    else:
        path = "/v1/search/public"
        headers = {"X-Keenable-Title": KEENABLE_APP_TITLE,
                   "User-Agent": USER_AGENT}
    url = KEENABLE_BASE_URL + path + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=KEENABLE_TIMEOUT_S) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise SearchError(
            f"Keenable search HTTP {exc.code}: {url}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise SearchError(f"Keenable search failed: {exc}") from exc


def search_live_keenable(query: str, api_key: str | None = None,
                         max_results: int = KEENABLE_MAX_RESULTS) -> list[dict]:
    """Keenable search (keyless public endpoint unless a key is set).

    Returns ranked results with URL, title, snippet (page text), and
    publication date. Raises SearchError on any failure so the caller
    can fall back to the public provider.
    """
    if api_key is None:
        api_key = os.environ.get("KEENABLE_API_KEY") or None
    params = {
        "query": query,
        "max_results": max_results,
        "snippet_max_length": KEENABLE_SNIPPET_CHARS,
    }
    payload = _keenable_get(params, api_key)
    results = []
    for item in payload.get("results", [])[:max_results]:
        published = (item.get("published_at") or "")[:10]
        results.append({
            "url": item["url"],
            "title": item.get("title", item["url"]),
            "snippet": item.get("snippet", ""),
            "published_date": published,
            "provider": "keenable",
        })
    return results


# --- DuckDuckGo Lite/HTML (fallback live provider) --------------------------

class _DDGParser(HTMLParser):
    """Parse DuckDuckGo Lite/HTML result pages (stdlib only).

    Lite pages list each result as ``<a class="result-link" href=...>``
    followed by a ``<td class="result-snippet">`` cell. The HTML
    endpoint uses the same class names.
    """

    def __init__(self) -> None:
        super().__init__()
        self.results: list[dict] = []
        self._current: dict | None = None
        self._in_link = False
        self._in_snippet = False
        self._snippet_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        attrs_dict = dict(attrs)
        classes = attrs_dict.get("class", "").split()
        if tag == "a" and "result-link" in classes:
            self._current = {"url": attrs_dict.get("href", ""),
                             "title": "", "snippet": ""}
            self._in_link = True
        elif tag == "td" and "result-snippet" in classes:
            self._in_snippet = True
            self._snippet_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_link:
            self._in_link = False
        elif tag == "td" and self._in_snippet:
            self._in_snippet = False
            if self._current is not None:
                self._current["snippet"] = " ".join(
                    " ".join(self._snippet_parts).split())
                if self._current["url"]:
                    self.results.append(self._current)
                self._current = None

    def handle_data(self, data: str) -> None:
        if self._in_link and self._current is not None:
            self._current["title"] += data.strip()
        elif self._in_snippet:
            self._snippet_parts.append(data)


def _unwrap_ddg_url(url: str) -> str:
    """DuckDuckGo wraps result links in a redirect (``/l/?uddg=<real>``).

    Unwrap it so citations point at the real source, not the redirect.
    """
    if "uddg=" not in url:
        return url
    parsed = urllib.parse.urlparse(url)
    target = urllib.parse.parse_qs(parsed.query).get("uddg", [""])[0]
    return target or url


def _ddg_fetch(url: str) -> list[dict]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=DDG_TIMEOUT_S) as response:
            html = response.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError) as exc:
        raise SearchError(f"DuckDuckGo search failed: {exc}") from exc
    parser = _DDGParser()
    parser.feed(html)
    return [
        {
            "url": _unwrap_ddg_url(result["url"]),
            "title": result["title"],
            "snippet": result["snippet"],
            "published_date": "",
            "provider": "duckduckgo",
        }
        for result in parser.results
    ]


def search_live_public(query: str,
                       max_results: int = KEENABLE_MAX_RESULTS) -> list[dict]:
    """Public web search fallback (DuckDuckGo Lite, then HTML endpoint).

    Retries each endpoint once. Raises SearchError only when both
    endpoints fail; an empty result list is a valid (if poor) answer.
    """
    encoded = urllib.parse.urlencode({"q": query})
    last_error: Exception | None = None
    for base in (DDG_LITE_URL, DDG_HTML_URL):
        for attempt in range(2):
            try:
                results = _ddg_fetch(base + "?" + encoded)
                return results[:max_results]
            except SearchError as exc:
                last_error = exc
                time.sleep(1.0 * (attempt + 1))
    raise SearchError(f"DuckDuckGo search failed on both endpoints: {last_error}")


# --- Dispatcher --------------------------------------------------------------

def search(query: str, *, mock: bool = True,
           api_key: str | None = None) -> list[dict]:
    """Search for sources about *query*.

    Mock mode searches the local sample catalogue. Live mode tries
    Keenable first (keyless public endpoint unless ``KEENABLE_API_KEY``
    is set), then the DuckDuckGo fallback. A failure everywhere returns
    ``[]`` -- the loop records the miss and continues with whatever
    sources it already has.
    """
    if mock:
        return search_mock(query)
    try:
        results = search_live_keenable(query, api_key=api_key)
        if results:
            return results
    except SearchError:
        pass
    try:
        return search_live_public(query)
    except SearchError:
        return []
