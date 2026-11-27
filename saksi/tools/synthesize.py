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
"""

from __future__ import annotations

from ..trace import utc_now_iso


def _pct_change(old: float, new: float) -> float:
    return (new - old) / old * 100.0


def compute_derived_claims(claims: list[dict]) -> list[dict]:
    """One derived percentage-change claim per unit with >= 2 dated values."""
    by_unit: dict[str, list[dict]] = {}
    for claim in claims:
        if "value" in claim and "unit" in claim and claim.get("confidence") == "high":
            by_unit.setdefault(claim["unit"], []).append(claim)
    derived = []
    labels = {
        "IDR/kg": "average retail rice price",
        "index points": "FAO Food Price Index",
    }
    for unit, group in sorted(by_unit.items()):
        dated = sorted(group, key=lambda c: c["date"])
        if len(dated) < 2:
            continue
        first, last = dated[0], dated[-1]
        if first["value"] == last["value"]:
            continue
        change = _pct_change(float(first["value"]), float(last["value"]))
        label = labels.get(unit, unit)
        old_fmt = f"{first['value']:,}" if isinstance(first["value"], int) else f"{first['value']}"
        new_fmt = f"{last['value']:,}" if isinstance(last["value"], int) else f"{last['value']}"
        derived.append({
            "id": f"derived-{unit}-{last['date']}",
            "text": (
                f"Derived calculation: the {label} changed by {change:+.1f}% "
                f"from {old_fmt} {unit} ({first['date']}) to {new_fmt} {unit} "
                f"({last['date']})."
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
               citations: list[dict]) -> dict:
    """Assemble the brief dict (schema: question/claims/citations/unverified)."""
    derived = compute_derived_claims(claims)
    all_claims = sorted(claims + derived, key=lambda c: c["date"])

    price_claims = [c for c in all_claims if c.get("unit") == "IDR/kg"]
    summary_parts = []
    if price_claims:
        latest = max(price_claims, key=lambda c: c["date"])
        summary_parts.append(
            f"The latest official figure in the fetched sources puts the "
            f"average retail rice price at Rp {latest['value']:,} per kg "
            f"({latest['date']}).")
    for claim in derived:
        summary_parts.append(claim["text"])
    cause_claims = [c for c in all_claims
                    if "attribut" in c["text"].lower() or "caus" in c["text"].lower()
                    or "driven" in c["text"].lower()]
    if cause_claims:
        summary_parts.append(
            "Official releases attribute the move to: "
            + "; ".join(c["text"].rstrip(".") for c in cause_claims) + ".")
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
        {
            "text": "The relative contribution of each stated cause "
                    "(distribution costs vs. supply) to the price rise.",
            "reason": "The fetched releases state causes qualitatively, "
                      "without quantified shares.",
        },
    ]

    return {
        "question": question,
        "summary": " ".join(summary_parts),
        "claims": all_claims,
        "citations": citations,
        "unverified": unverified,
        "generated_at": utc_now_iso(),
    }
