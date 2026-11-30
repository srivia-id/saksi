"""``fetch_url`` tool.

Fetches one page, subject to the guardrails: http/https only, allowlisted
domains in live mode, a 1 MB size cap, and a 15 s timeout. No credentials
are ever sent and no POST is ever made -- GET only.

HTML pages are reduced to clean text before they leave this tool
(scripts, styles, navigation markup and tags are stripped), so the
extraction stage works on readable sentences instead of raw markup.

Mock mode: ``mock://<id>`` URLs resolve to local sample files in
``saksi/mock_data/``. No network is touched.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .. import guardrails
from ..trace import utc_now_iso

MOCK_DATA_DIR = Path(__file__).resolve().parent.parent / "mock_data"


class FetchError(RuntimeError):
    """A fetch failed (network, size cap, or guardrail refusal)."""


def html_to_text(page_html: str) -> tuple[str, str]:
    """Reduce an HTML page to clean readable text + best-effort title.

    Strips ``<script>``, ``<style>``, ``<noscript>`` and all other tags,
    decodes entities, and collapses whitespace. Returns ``(title, text)``.
    """
    title = ""
    title_match = re.search(r"<title[^>]*>(.*?)</title>", page_html,
                            flags=re.S | re.I)
    if title_match:
        title = html.unescape(re.sub(r"<[^>]+>", " ", title_match.group(1)))
        title = " ".join(title.split())
    text = re.sub(r"<(script|style|noscript|template)[^>]*>.*?</\1>",
                  " ", page_html, flags=re.S | re.I)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)
    return title, text


class FetchError(RuntimeError):
    """A fetch failed (network, size cap, or guardrail refusal)."""


def _load_manifest() -> list[dict]:
    manifest_path = MOCK_DATA_DIR / "manifest.json"
    with manifest_path.open(encoding="utf-8") as handle:
        return json.load(handle)["sources"]


def fetch_mock(url: str) -> dict:
    """Resolve a ``mock://`` URL to a local sample file."""
    parsed = urlparse(url)
    source_id = parsed.netloc or parsed.path.lstrip("/")
    for source in _load_manifest():
        if source["url"] == url or source["id"] == source_id:
            file_path = MOCK_DATA_DIR / source["file"]
            text = file_path.read_text(encoding="utf-8")
            return {
                "url": url,
                "title": source["title"],
                "text": text,
                "published_date": source.get("published_date", ""),
                "fetched_at": utc_now_iso(),
                "bytes": len(text.encode("utf-8")),
                "provider": "mock",
            }
    raise FetchError(f"no mock source for URL: {url}")


def fetch_live(url: str) -> dict:
    """Real HTTP GET, guarded. Used only outside mock mode."""
    guardrails.validate_url(url, mock=False)
    request = Request(url, headers={"User-Agent": "SAKSI/0.1 (research agent)"})
    try:
        with urlopen(request, timeout=guardrails.FETCH_TIMEOUT_S) as response:
            chunks = []
            total = 0
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > guardrails.MAX_FETCH_BYTES:
                    raise FetchError(
                        f"fetch size cap exceeded ({guardrails.MAX_FETCH_BYTES} bytes): {url}")
                chunks.append(chunk)
            raw = b"".join(chunks)
    except FetchError:
        raise
    except Exception as exc:  # network errors, timeouts, HTTP errors
        raise FetchError(f"fetch failed for {url}: {exc}") from exc
    charset = response.headers.get_content_charset() or "utf-8"
    text = raw.decode(charset, errors="replace")
    content_type = response.headers.get_content_type() or ""
    title = url
    if "html" in content_type or text.lstrip().lower().startswith(
            ("<!doctype html", "<html")):
        title, text = html_to_text(text)
        title = title or url
    return {
        "url": url,
        "title": title,
        "text": text,
        "published_date": "",
        "fetched_at": utc_now_iso(),
        "bytes": total,
        "provider": "live",
    }


def fetch(url: str, *, mock: bool = True) -> dict:
    """Fetch one URL. Mock mode reads local sample files; live mode GETs."""
    if mock:
        guardrails.validate_url(url, mock=True)
        return fetch_mock(url)
    return fetch_live(url)
