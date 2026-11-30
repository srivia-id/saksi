"""``extract_facts`` tool.

Extracts dated claims from fetched text. A claim is a small, checkable
fact: claim text, fact date, source URL, and a supporting quote.

Two kinds of input are handled:

1. **Structured sample sources** carry facts as lines::

       FACT | 2026-11-02 | <claim text> | "<supporting quote>"

   These are the mock-mode sources. FACT lines are extracted verbatim
   with ``high`` confidence.
2. **Real fetched pages and search snippets.** A deterministic,
   model-free extractor splits the text into sentences and keeps the
   ones that carry a number *and* a date (explicit in the sentence, or
   the page's publication date as a fallback) *and* a topic word from
   the research question. Those claims get ``medium`` confidence: the
   number and the date are visible in the text, but no model checked
   the sentence against the question.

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
_RUPIAH_RE = re.compile(r"Rp\s*([\d.,]+)")
_PERCENT_RE = re.compile(r"([\d][\d.,]*)\s*(?:%|percent|persen)", re.I)
_POINTS_RE = re.compile(r"([\d]+(?:\.\d+)?)\s*points", re.I)

# --- dates: ISO, long English/Indonesian, abbreviated, month-year ---------
_MONTHS = {
    "january": 1, "januari": 1, "jan": 1,
    "february": 2, "februari": 2, "feb": 2,
    "march": 3, "maret": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5, "mei": 5,
    "june": 6, "juni": 6, "jun": 6,
    "july": 7, "juli": 7, "jul": 7,
    "august": 8, "agustus": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oktober": 10, "oct": 10, "okt": 10,
    "november": 11, "nov": 11,
    "december": 12, "desember": 12, "dec": 12, "des": 12,
}
_MONTH_NAMES = "|".join(sorted(_MONTHS, key=len, reverse=True))
_ISO_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_DMY_RE = re.compile(
    r"(\d{1,2})\s+(" + _MONTH_NAMES + r")\s+(\d{4})", re.I)
_MDY_RE = re.compile(
    r"(" + _MONTH_NAMES + r")\s+(\d{1,2}),?\s+(\d{4})", re.I)
_MY_RE = re.compile(
    r"(" + _MONTH_NAMES + r")\s+(\d{4})", re.I)

MAX_GENERIC_CLAIMS_PER_PAGE = 12
MAX_CLAIM_CHARS = 400

# Lines that are almost certainly page chrome, not content.
_JUNK_RES = [
    re.compile(r"^(menu|search|login|sign in|subscribe|newsletter|cookie|privacy policy|terms of use)", re.I),
    re.compile(r"^(home|beranda|share|follow us|advertisement)\b", re.I),
]

# Commodity terms from a *different* sub-index than the question's
# subject. A sentence about the FAO dairy sub-index (skim milk powder,
# butter, cheese) is not a claim about rice prices, even though it
# carries a number, a date, and the generic word "prices" — that is
# how a dairy claim ended up in the 27 Nov 2026 demo brief. Such
# sentences are dropped unless they also carry a core anchor of the
# question: the subject itself (rice/beras) or the overall index
# ("food price index", "world food prices"). A sentence about the
# overall index that merely *mentions* dairy ("world food prices edged
# lower ... as dairy and meat prices fell") is kept: it is about the
# index, not the dairy sub-index.
_OFF_TOPIC_COMMODITIES = (
    "skim milk", "whole milk powder", "milk powder", "dairy",
    "butter", "cheese", "smp", "wmp",
    "meat", "poultry", "bovine", "pigmeat",
    "sugar", "vegetable oil", "palm oil", "sunflower oil",
)
_CORE_ANCHOR_RES = [
    re.compile(r"\brice\b", re.I),
    re.compile(r"\bberas\b", re.I),
    re.compile(r"food price index", re.I),
    re.compile(r"world food prices", re.I),
]


def _is_off_topic(sentence: str) -> bool:
    """True when a sentence is about another commodity, not the question.

    Only applies to the generic sentence extractor (real pages/snippets):
    FACT lines from curated mock sources are taken as written.
    """
    lowered = sentence.lower()
    if any(pattern.search(lowered) for pattern in _CORE_ANCHOR_RES):
        return False
    return any(
        re.search(r"\b" + re.escape(term) + r"\b", lowered)
        for term in _OFF_TOPIC_COMMODITIES)


def _parse_number_token(raw: str) -> float | int | None:
    """Parse a number token, tolerating ID/EN thousands separators.

    ``15.716`` and ``16,450`` are thousands (15,716 / 16,450);
    ``128.4`` and ``0,01`` are decimals. A token with exactly one
    separator followed by exactly three digits is read as thousands.
    """
    token = raw.strip().rstrip(".,")  # sentence-final punctuation (Rp14.900.)
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", token):
        return int(token.replace(".", "").replace(",", ""))
    if "," in token and "." not in token:
        parts = token.split(",")
        if len(parts) == 2 and len(parts[1]) == 3:
            return int(token.replace(",", ""))
        return float(token.replace(",", "."))
    if "." in token:
        return float(token)
    try:
        return int(token)
    except ValueError:
        return None


def _numeric_value(claim_text: str) -> tuple[float | int | None, str | None]:
    """Extract a number + unit from claim text, if it carries one.

    When a sentence carries several numbers (``133.9 points ... down 1.0
    percent``), the FIRST number is the figure the sentence is about;
    later numbers are comparisons. The unit follows that first number.

    A regulated ceiling price (HET / maximum retail price) gets its own
    unit: it is a policy number, not a market observation, and must
    never be averaged or differenced against market prices.
    """
    text_lower = claim_text.lower()
    is_ceiling = ("het" in text_lower or "ceiling" in text_lower
                  or "harga eceran tertinggi" in text_lower)
    candidates: list[tuple[int, float | int | None, str | None]] = []
    rupiah = _RUPIAH_RE.search(claim_text)
    if rupiah:
        unit = "IDR/kg ceiling" if is_ceiling else "IDR/kg"
        candidates.append((rupiah.start(), _parse_number_token(rupiah.group(1)), unit))
    percent = _PERCENT_RE.search(claim_text)
    if percent:
        candidates.append((percent.start(), _parse_number_token(percent.group(1)), "%"))
    points = _POINTS_RE.search(claim_text)
    if points:
        candidates.append((points.start(), float(points.group(1)), "index points"))
    for _, value, unit in sorted(candidates, key=lambda c: c[0]):
        if value is not None:
            return value, unit
    return None, None


def _find_date(text: str) -> str | None:
    """Find the first date in *text*; returns YYYY-MM-DD or None.

    Month-year dates resolve to the first of the month. No date is
    invented when the text carries none.
    """
    match = _ISO_RE.search(text)
    if match:
        return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
    match = _DMY_RE.search(text)
    if match:
        day, month, year = match.groups()
        return f"{year}-{_MONTHS[month.lower()]:02d}-{int(day):02d}"
    match = _MDY_RE.search(text)
    if match:
        month, day, year = match.groups()
        return f"{year}-{_MONTHS[month.lower()]:02d}-{int(day):02d}"
    match = _MY_RE.search(text)
    if match:
        month, year = match.groups()
        return f"{year}-{_MONTHS[month.lower()]:02d}-01"
    return None


def _clean_markdown(text: str) -> str:
    """Strip Markdown syntax (images, links, emphasis) from snippet text.

    Heading lines are dropped entirely: a snippet's ``# Title`` line is
    a headline, not a content sentence, and must not become a claim.
    """
    lines = []
    for line in text.splitlines():
        if line.strip().startswith("#"):
            continue
        lines.append(line)
    text = "\n".join(lines)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)          # images
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)       # links -> text
    text = re.sub(r"[*_]{1,3}([^*_]+)[*_]{1,3}", r"\1", text)  # emphasis
    return text


def _split_sentences(text: str) -> list[str]:
    """Split cleaned text into candidate sentences."""
    sentences: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"“\(\[»«])",
                         line)
        for part in parts:
            sentence = " ".join(part.split())
            if sentence:
                sentences.append(sentence)
    return sentences


def _is_junk(sentence: str) -> bool:
    # Terse price lines ("Premium Rice: Rp15,710/kg") are short but real;
    # the number + topic-word checks do the filtering, not length alone.
    if len(sentence) < 25:
        return True
    return any(pattern.search(sentence) for pattern in _JUNK_RES)


def _generic_claims(text: str, source_url: str, published_date: str,
                    topic_words: set[str]) -> list[dict]:
    """Extract dated, numeric, on-topic claims from free text."""
    cleaned = _clean_markdown(text)
    claims: list[dict] = []
    seen_texts: set[str] = set()
    host = re.sub(r"[^A-Za-z0-9]+", "-", source_url.split("://")[-1])[:60]
    for sentence in _split_sentences(cleaned):
        if len(claims) >= MAX_GENERIC_CLAIMS_PER_PAGE:
            break
        if _is_junk(sentence):
            continue
        words = set(re.findall(r"[a-z]+", sentence.lower()))
        if topic_words and not (words & topic_words):
            continue
        if _is_off_topic(sentence):
            continue
        value, unit = _numeric_value(sentence)
        if value is None:
            continue
        date = _find_date(sentence) or (published_date or None)
        if not date:
            continue
        claim_text = sentence if len(sentence) <= MAX_CLAIM_CHARS else (
            sentence[:MAX_CLAIM_CHARS].rsplit(" ", 1)[0] + "…")
        if claim_text.lower() in seen_texts:
            continue
        seen_texts.add(claim_text.lower())
        claim = {
            "id": f"{host}-{date}-{len(claims) + 1}",
            "text": claim_text,
            "date": date,
            "source_url": source_url,
            "quote": claim_text,
            "confidence": "medium",
            "value": value,
            "unit": unit,
        }
        if guardrails.validate_claim(claim):
            continue
        claims.append(claim)
    return claims


def extract_facts(text: str, source_url: str, published_date: str = "",
                  title: str = "", topic_words: set[str] | None = None) -> dict:
    """Extract dated claims from one fetched page.

    Returns ``{"claims": [...], "security_findings": [...], "dropped": n}``.
    FACT lines (mock sources) are extracted verbatim; anything else goes
    through the generic sentence extractor.
    """
    security_findings = guardrails.find_suspicious_instructions(text)
    suspicious_lines = {f["line"] for f in security_findings}

    claims: list[dict] = []
    dropped = 0
    fact_lines = 0
    for lineno, line in enumerate(text.splitlines(), start=1):
        if lineno in suspicious_lines:
            continue  # embedded instruction: never extracted, never acted on
        match = _FACT_RE.match(line.strip())
        if not match:
            continue
        fact_lines += 1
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

    if not fact_lines:
        claims.extend(_generic_claims(
            text, source_url, published_date, topic_words or set()))
    return {
        "claims": claims,
        "security_findings": security_findings,
        "dropped": dropped,
    }
