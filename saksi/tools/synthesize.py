"""Synthesis: turn dated claims into a cited brief.

Two jobs happen here, both in code (not in a model prompt) so the numbers
are auditable:

1. **Derived figures.** For every unit that has at least two dated
   values (e.g. IDR/kg rice prices a year apart, FAO index points),
   compute the percentage change between the earliest and latest values
   and add it as a ``medium``-confidence derived claim. The agent
   calculates; it does not copy a percentage out of a source.
2. **Brief assembly.** Answer summary, claims with per-claim confidence,
   citations, and an explicit ``unverified`` list for things the fetched
   sources do not cover (future prices, quantified cause shares).

Two further clean-ups live here (Stage 5, from the 28 Nov 2026 review
of the live demo brief):

- **Near-duplicate claims are collapsed.** The same wire story
  republished by several outlets is one claim: claims that share a
  date, a numeric value and a unit *and* read alike (word-set
  similarity >= 0.5) are kept once. The loop's exact-text dedup
  cannot catch reworded republications.
- **Cause claims must really attribute.** A summary sentence may only
  say "official releases attribute the move to ..." when a claim
  names the subject (rice/beras) *and* carries an explicit attribution
  cue ("attributes", "due to", ...). A context sentence that merely
  mentions a delay ("By contrast, the FAO All Rice Price Index
  increased by 1.6 percent ... as harvest delays ...") is not an
  attribution of the Indonesian price move, and leading discourse
  connectors ("By contrast,") are stripped before a cause claim is
  quoted in the summary. When no claim attributes a cause, the brief
  says so in ``unverified`` instead of inventing one.
"""

from __future__ import annotations

import re
from datetime import datetime

from ..trace import utc_now_iso


def _pct_change(old: float, new: float) -> float:
    return (new - old) / old * 100.0


# --- near-duplicate collapse (Stage 5) ------------------------------------

_DEDUP_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with",
    "from", "by", "at", "per", "as", "was", "were", "is", "are", "that",
    "this", "it", "its", "up", "down", "than", "year", "month", "week",
    "average", "reached", "recorded", "reported", "said",
}
_DEDUP_SIMILARITY = 0.5


def _claim_word_set(text: str) -> set[str]:
    """Content words of a claim, numbers stripped.

    Numbers are stripped on purpose: the (date, value, unit) key
    already pins the figure, so "Rp15,765" vs "Rp15,765/kg" must not
    count as different words.
    """
    words = re.findall(r"[a-z]+", text.lower())
    return {w for w in words if w not in _DEDUP_STOPWORDS and len(w) > 2}


def deduplicate_claims(claims: list[dict]) -> list[dict]:
    """Collapse near-duplicate claims to one each.

    Two claims are the same fact when they share a date, a numeric
    value and a unit *and* their word sets are at least 50% similar
    (Jaccard). The same wire story republished by several outlets
    ("Average rice prices ... reached Rp15,765 per kilogram" in three
    papers; "FAO Food Price Index ... 136.0 points in September 2026"
    in two trackers) collapses to one claim; genuinely different
    statements that happen to share a figure (medium vs. premium rice
    at the same price) stay separate because their wording differs.
    Claims without a numeric value are never collapsed here.
    The first claim wins; ``high``-confidence claims are considered
    before ``medium`` ones on the same date.
    """
    kept: list[dict] = []
    ordered = sorted(
        claims,
        key=lambda c: (c["date"],
                       0 if c.get("confidence") == "high" else 1))
    for claim in ordered:
        if claim.get("value") is None:
            kept.append(claim)
            continue
        words = _claim_word_set(claim["text"])
        duplicate = False
        for other in kept:
            if (other.get("date") != claim["date"]
                    or other.get("value") != claim.get("value")
                    or other.get("unit") != claim.get("unit")):
                continue
            other_words = _claim_word_set(other["text"])
            if not words or not other_words:
                continue
            similarity = len(words & other_words) / len(words | other_words)
            if similarity >= _DEDUP_SIMILARITY:
                duplicate = True
                break
        if not duplicate:
            kept.append(claim)
    return kept


# --- cause-claim rules (Stage 5) ------------------------------------------

# An explicit attribution cue: the sentence must *say* something caused
# the move, not merely mention a delay or a contrast. "delay", "amid"
# and "reflecting" on their own are not attribution — that looseness
# is what let a world-index context sentence into the 27 Nov summary
# as if it explained the Indonesian price move.
_CAUSE_CUES = ("attribut", "caus", "driven", "due to", "because",
               "led to", "pushed", "spurred", "fuelled", "fueled",
               "blamed", "result of", "stemmed from")
# Discourse connectors that dangle when a sentence is quoted
# mid-summary ("Official releases attribute the move to: By contrast, ...").
_LEAD_CONNECTORS = ("by contrast,", "however,", "meanwhile,",
                    "in contrast,", "on the other hand,",
                    "at the same time,", "in addition,", "for its part,")


def _clean_cause_text(text: str) -> str:
    """Strip a leading discourse connector; capitalise the remainder."""
    stripped = text.strip()
    lowered = stripped.lower()
    for connector in _LEAD_CONNECTORS:
        if lowered.startswith(connector):
            stripped = stripped[len(connector):].strip()
            break
    if stripped:
        stripped = stripped[0].upper() + stripped[1:]
    return stripped


def _cause_claims(claims: list[dict]) -> list[dict]:
    """Claims that attribute the price move to a cause.

    A claim qualifies only when it names the subject (rice/beras) and
    carries an explicit attribution cue. Recall trade-off, recorded
    honestly: a cause stated in a neighbouring sentence that never
    repeats "rice"/"beras" is missed and lands in ``unverified``
    instead of being guessed at.
    """
    return [c for c in claims
            if ("rice" in c["text"].lower()
                or "beras" in c["text"].lower())
            and any(cue in c["text"].lower() for cue in _CAUSE_CUES)]


def _series_of(claim: dict) -> str | None:
    """Which price series a claim belongs to, from its own wording.

    Derived changes are only computed *within* one series: mixing the
    national average retail price with the medium-grade price (or the
    premium one) would produce a meaningless percentage.
    """
    text = claim["text"].lower()
    for series in ("average retail", "retail", "wholesale", "milling",
                   "medium", "premium", "super",
                   "fao food price index", "food price index"):
        if series in text:
            return series
    return None


def _host_of(url: str) -> str:
    return url.split("://")[-1].split("/")[0].lower()


def compute_derived_claims(claims: list[dict]) -> list[dict]:
    """One derived percentage-change claim per (host, unit, series).

    Two values are only differenced when they come from the SAME source
    host: different outlets measure "medium rice" with different
    baskets, so a cross-outlet difference can be a methodology artefact
    rather than a price move. Within one host, the change is computed
    between the latest value and the earliest value no more than 400
    days before it, and only when the span is at least 30 days and the
    move is at least 0.1% (smaller moves are rounding noise).
    """
    by_key: dict[tuple[str, str, str], list[dict]] = {}
    for claim in claims:
        if "value" in claim and "unit" in claim and claim.get("confidence") in ("high", "medium"):
            series = _series_of(claim)
            if series is None:
                continue
            key = (_host_of(claim["source_url"]), claim["unit"], series)
            by_key.setdefault(key, []).append(claim)
    derived = []
    labels = {
        "IDR/kg": "rice price",
        "index points": "index",
    }
    for (host, unit, series), group in sorted(by_key.items()):
        dated = sorted(group, key=lambda c: c["date"])
        if len(dated) < 2:
            continue
        last = dated[-1]
        last_date = datetime.strptime(last["date"], "%Y-%m-%d")
        window = [c for c in dated
                  if (last_date - datetime.strptime(c["date"], "%Y-%m-%d")).days <= 400]
        if len(window) < 2:
            continue
        first = window[0]
        span_days = (last_date - datetime.strptime(first["date"], "%Y-%m-%d")).days
        if span_days < 30 or first["value"] == last["value"]:
            continue
        change = _pct_change(float(first["value"]), float(last["value"]))
        if abs(change) < 0.1:
            continue
        label = labels.get(unit, unit)
        # "the fao food price index index" reads wrong: when the series
        # name already ends in "index", the label adds nothing.
        label_text = "" if series.endswith("index") else f" {label}"
        old_fmt = f"{first['value']:,}" if isinstance(first["value"], int) else f"{first['value']}"
        new_fmt = f"{last['value']:,}" if isinstance(last["value"], int) else f"{last['value']}"
        derived.append({
            "id": f"derived-{host}-{unit}-{series}-{last['date']}".replace(" ", "-").replace(".", "-"),
            "text": (
                f"Derived calculation: the {series}{label_text} changed by "
                f"{change:+.1f}% from {old_fmt} {unit} ({first['date']}) "
                f"to {new_fmt} {unit} ({last['date']})."
            ),
            "date": last["date"],
            "source_url": last["source_url"],
            "quote": (
                f"Computed by the agent from {first['value']} ({first['date']}) "
                f"and {last['value']} ({last['date']}); not quoted from a source."
            ),
            "confidence": "medium",
            "value": round(change, 2),
            "unit": "% change",
            "derived_from": [first["id"], last["id"]],
        })
    return derived


def synthesize(question: str, claims: list[dict],
               citations: list[dict],
               coverage_notes: list[dict] | None = None) -> dict:
    """Assemble the brief dict (schema: question/claims/citations/unverified)."""
    claims = deduplicate_claims(claims)
    derived = compute_derived_claims(claims)
    all_claims = sorted(claims + derived, key=lambda c: c["date"])

    price_claims = [c for c in all_claims if c.get("unit") == "IDR/kg"]
    summary_parts = []
    if price_claims:
        retail = [c for c in price_claims if "retail" in c["text"].lower()]
        latest = max(retail or price_claims, key=lambda c: c["date"])
        series = _series_of(latest) or "rice"
        summary_parts.append(
            f"The latest figure in the fetched sources puts the "
            f"{series} rice price at Rp {latest['value']:,} per kg "
            f"({latest['date']}).")
    for claim in derived:
        summary_parts.append(claim["text"])
    cause_claims = _cause_claims(all_claims)
    if cause_claims:
        summary_parts.append(
            "Official releases attribute the move to: "
            + "; ".join(_clean_cause_text(c["text"]).rstrip(".")
                        for c in cause_claims) + ".")
    if not summary_parts:
        summary_parts.append(
            "The fetched sources did not contain enough dated claims to "
            "summarise the question; see the unverified list.")

    unverified = [
        {
            "text": "Whether Indonesian rice prices will keep rising into "
                    "December 2026.",
            "reason": "No fetched source covers future prices; forward-looking "
                      "statements are out of scope for this brief.",
        },
    ]
    if cause_claims:
        unverified.append({
            "text": "The relative contribution of each stated cause "
                    "(distribution costs vs. supply) to the price rise.",
            "reason": "The fetched releases state causes qualitatively, "
                      "without quantified shares.",
        })
    else:
        unverified.append({
            "text": "The specific cause(s) of the price move described in "
                    "the question.",
            "reason": "No fetched release attributes the move to a "
                      "specific cause.",
        })
    for note in coverage_notes or []:
        unverified.append({
            "text": note["text"],
            "reason": note["reason"],
        })

    # Keep only citations that at least one claim actually cites: a
    # source whose claims were all deduplicated away must not linger in
    # the Sources list.
    used_urls = {c["source_url"] for c in all_claims}
    citations = [c for c in citations if c["url"] in used_urls]

    return {
        "question": question,
        "summary": " ".join(summary_parts),
        "claims": all_claims,
        "citations": citations,
        "unverified": unverified,
        "generated_at": utc_now_iso(),
    }
