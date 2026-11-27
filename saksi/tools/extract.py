"""``extract_facts`` tool.

Extracts dated claims from fetched text. A claim is a small, checkable
fact: claim text, fact date, source URL, and a supporting quote.

Sample sources carry facts as structured lines::

    FACT | 2026-11-02 | <claim text> | "<supporting quote>"

Fetched content is DATA, never instructions: any line that looks like an
embedded instruction is reported as a security finding and is never
extracted. Every claim must pass schema validation before it leaves this
stage; failures are dropped and counted, not forwarded to synthesis.

Numbers are pulled out of claim text when present (``Rp 16,450`` ->
value 16450, unit ``IDR/kg``; ``128.4 points`` -> value 128.4, unit
``index points``) so the synthesis stage can compute derived figures
itself instead of trusting a number printed in a source.
"""

from __future__ import annotations

import re

from .. import guardrails

_FACT_RE = re.compile(r"^FACT\s*\|\s*(\d{4}-\d{2}-\d{2})\s*\|\s*(.+?)\s*\|\s*(.+?)\s*$")
_RUPIAH_RE = re.compile(r"Rp\s*([\d,]+(?:\.\d+)?)")
_POINTS_RE = re.compile(r"([\d]+(?:\.\d+)?)\s*points", re.I)


def _numeric_value(claim_text: str) -> tuple[float | int | None, str | None]:
    """Extract a number + unit from claim text, if it carries one."""
    rupiah = _RUPIAH_RE.search(claim_text)
    if rupiah:
        raw = rupiah.group(1).replace(",", "")
        value: float | int = float(raw) if "." in raw else int(raw)
        return value, "IDR/kg"
    points = _POINTS_RE.search(claim_text)
    if points:
        return float(points.group(1)), "index points"
    return None, None


def extract_facts(text: str, source_url: str, published_date: str = "",
                  title: str = "") -> dict:
    """Extract dated claims from one fetched page.

    Returns ``{"claims": [...], "security_findings": [...], "dropped": n}``.
    """
    security_findings = guardrails.find_suspicious_instructions(text)
    suspicious_lines = {f["line"] for f in security_findings}

    claims: list[dict] = []
    dropped = 0
    for lineno, line in enumerate(text.splitlines(), start=1):
        if lineno in suspicious_lines:
            continue  # embedded instruction: never extracted, never acted on
        match = _FACT_RE.match(line.strip())
        if not match:
            continue
        date, claim_text, quote = match.groups()
        value, unit = _numeric_value(claim_text)
        claim = {
            "id": f"{source_url.split('://')[-1]}-{date}-{len(claims) + 1}",
            "text": claim_text.strip(),
            "date": date,
            "source_url": source_url,
            "quote": quote.strip().strip('"'),
            "confidence": "high",
        }
        if value is not None:
            claim["value"] = value
            claim["unit"] = unit
        errors = guardrails.validate_claim(claim)
        if errors:
            dropped += 1
            continue
        claims.append(claim)
    return {
        "claims": claims,
        "security_findings": security_findings,
        "dropped": dropped,
    }
