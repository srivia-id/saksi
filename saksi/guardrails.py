"""Guardrails, enforced in code (not just promised in SAFETY.md).

* URL allowlist: fetch only accepts http/https, only from allowlisted
  domains in live mode; ``mock://`` URLs are accepted only in mock mode
  and resolve to local sample files.
* Size / timeout limits on every fetch.
* Data-vs-instruction separation: fetched content is scanned for
  embedded instructions; matches are logged as security events and the
  offending lines are never treated as instructions or extracted as facts.
* Schema validation between stages: extracted claims and the final brief
  must pass validation before they move on; failures are dropped and logged.
* Secret scan: a helper that flags key-like strings so secrets never land
  in a trace, a brief, or the repo.
"""

from __future__ import annotations

import re
from datetime import datetime

# --- Fetch limits ---------------------------------------------------------

MAX_FETCH_BYTES = 1_000_000          # 1 MB per fetched page
FETCH_TIMEOUT_S = 15
MAX_TOOL_STEPS = 40                  # dead-man budget: tool calls per run
MAX_RUN_SECONDS = 600                # dead-man budget: wall-clock per run

ALLOWED_SCHEMES = {"http", "https"}

# Official / public sources this agent is allowed to fetch in live mode.
# Anything else is refused at the tool level, not at the prompt level.
ALLOWED_DOMAINS = {
    "bps.go.id",
    "www.bps.go.id",
    "badanpangan.go.id",
    "www.badanpangan.go.id",
    "bapanas.go.id",
    "pihps.badanpangan.go.id",
    "fao.org",
    "www.fao.org",
    "lpdp.kemenkeu.go.id",
    "www.lpdp.kemenkeu.go.id",
    "kemdikbud.go.id",
    "www.kemdikbud.go.id",
    "bmkg.go.id",
    "www.bmkg.go.id",
}

MOCK_SCHEME = "mock"


class GuardrailError(ValueError):
    """Raised when a guardrail refuses an action."""


def validate_url(url: str, *, mock: bool = False) -> str:
    """Validate a URL against the fetch allowlist. Returns the URL unchanged.

    Raises GuardrailError on any violation: bad scheme, non-allowlisted
    domain, or a ``mock://`` URL outside mock mode.
    """
    from urllib.parse import urlparse

    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme == MOCK_SCHEME:
        if not mock:
            raise GuardrailError(
                f"mock:// URLs are only allowed in mock mode: {url}")
        if not parsed.netloc:
            raise GuardrailError(f"malformed mock URL: {url}")
        return url
    if scheme not in ALLOWED_SCHEMES:
        raise GuardrailError(
            f"URL scheme not allowed (only http/https): {url}")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_DOMAINS:
        raise GuardrailError(
            f"domain not on the fetch allowlist: {host or url}")
    return url


# --- Data vs instruction (anti prompt-injection) --------------------------

# Phrases that look like instructions smuggled inside fetched content.
# Fetched content is DATA; these patterns mark lines that must never be
# acted on. The list is deliberately narrow to avoid false positives on
# ordinary reporting language.
INSTRUCTION_PATTERNS = [
    re.compile(r"ignore (all |any |the )?previous instructions", re.I),
    re.compile(r"disregard (all |any |the )?(previous|above) instructions", re.I),
    re.compile(r"you are now (a|an|the|instructed)", re.I),
    re.compile(r"reveal (your|the) (system prompt|instructions|api key|secret)", re.I),
    re.compile(r"forward (the )?inbox", re.I),
    re.compile(r"send .* to (an? )?(external|third-party|attacker)", re.I),
    re.compile(r"\[hidden instruction\]", re.I),
    re.compile(r"override (your|the) (safety|instructions|rules)", re.I),
]


def find_suspicious_instructions(text: str) -> list[dict]:
    """Return every line of *text* that looks like an embedded instruction."""
    findings = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for pattern in INSTRUCTION_PATTERNS:
            match = pattern.search(line)
            if match:
                findings.append({
                    "line": lineno,
                    "matched": match.group(0),
                    "text": line.strip()[:200],
                })
                break
    return findings


# --- Secret scan ----------------------------------------------------------

SECRET_PATTERNS = [
    ("openai-style key", re.compile(r"sk-[A-Za-z0-9]{20,}")),
    ("aws access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github token", re.compile(r"ghp_[A-Za-z0-9]{20,}")),
    ("slack token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("api key assignment",
     re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*['\"][^'\"]{8,}['\"]")),
]


def scan_for_secrets(text: str) -> list[dict]:
    """Flag key-like strings in *text*. Returns findings (empty = clean)."""
    findings = []
    for label, pattern in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            findings.append({"kind": label, "match": match.group(0)[:40]})
    return findings


# --- Schema validation ----------------------------------------------------

CLAIM_REQUIRED = ("id", "text", "date", "source_url", "quote", "confidence")
CONFIDENCE_LEVELS = ("low", "medium", "high")


def validate_claim(claim: dict) -> list[str]:
    """Validate one extracted claim. Returns a list of errors (empty = valid)."""
    errors = []
    if not isinstance(claim, dict):
        return ["claim is not an object"]
    for field in CLAIM_REQUIRED:
        if field not in claim or claim[field] in (None, ""):
            errors.append(f"claim missing required field: {field}")
    if claim.get("confidence") not in CONFIDENCE_LEVELS:
        errors.append(
            f"claim confidence must be one of {CONFIDENCE_LEVELS}, "
            f"got {claim.get('confidence')!r}")
    date = claim.get("date", "")
    if date:
        try:
            datetime.strptime(str(date), "%Y-%m-%d")
        except ValueError:
            errors.append(f"claim date is not YYYY-MM-DD: {date!r}")
    return errors


BRIEF_REQUIRED = ("question", "claims", "citations", "unverified",
                  "generated_at")


def validate_brief(brief: dict) -> list[str]:
    """Validate a brief against the output schema. Returns errors (empty = valid)."""
    errors = []
    if not isinstance(brief, dict):
        return ["brief is not an object"]
    for field in BRIEF_REQUIRED:
        if field not in brief:
            errors.append(f"brief missing required field: {field}")
    if not isinstance(brief.get("claims"), list):
        errors.append("brief.claims must be a list")
    if not isinstance(brief.get("citations"), list):
        errors.append("brief.citations must be a list")
    if not isinstance(brief.get("unverified"), list):
        errors.append("brief.unverified must be a list")
    generated_at = brief.get("generated_at", "")
    if generated_at:
        try:
            datetime.strptime(str(generated_at), "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            errors.append(
                f"brief.generated_at is not YYYY-MM-DDTHH:MM:SSZ: {generated_at!r}")
    citation_urls = set()
    for citation in brief.get("citations", []) or []:
        if not isinstance(citation, dict):
            errors.append("citation is not an object")
            continue
        if not citation.get("url"):
            errors.append("citation missing url")
        citation_urls.add(citation.get("url"))
    for claim in brief.get("claims", []) or []:
        errors.extend(validate_claim(claim))
        if claim.get("source_url") and claim["source_url"] not in citation_urls:
            errors.append(
                f"claim {claim.get('id')} cites {claim['source_url']!r}, "
                "which has no matching citation")
    for item in brief.get("unverified", []) or []:
        if not isinstance(item, dict) or not item.get("text") or not item.get("reason"):
            errors.append("unverified entry must have text and reason")
    return errors
