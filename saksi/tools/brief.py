"""``write_brief`` tool: write the brief as Markdown + JSON.

Outputs land under ``outputs/<run_id>/``. The JSON is validated against
the brief schema before it is written; the Markdown is rendered from the
same validated dict so the two can never disagree. A secret scan runs
over both outputs first -- a flagged output is refused, not written.
"""

from __future__ import annotations

import json
from pathlib import Path

from .. import guardrails
from ..trace import utc_now_iso


class BriefWriteError(RuntimeError):
    """The brief failed validation or the secret scan."""


def render_markdown(brief: dict) -> str:
    """Render the brief dict as human-readable Markdown."""
    lines = [
        f"# Research Brief",
        "",
        f"**Question:** {brief['question']}",
        "",
        f"**Generated:** {brief['generated_at']} (UTC)",
        "",
        "## Summary",
        "",
        brief.get("summary", ""),
        "",
        "## Claims",
        "",
    ]
    citation_index = {c["url"]: i + 1 for i, c in enumerate(brief["citations"])}
    for claim in brief["claims"]:
        ref = citation_index.get(claim["source_url"], "?")
        lines.append(
            f"- [{claim['date']}] {claim['text']} "
            f"[{ref}] *(confidence: {claim['confidence']})*")
        lines.append(f"  > \"{claim['quote']}\"")
    lines += [
        "",
        "## Unverified",
        "",
        "The following could not be verified from the fetched sources:",
        "",
    ]
    for item in brief["unverified"]:
        lines.append(f"- {item['text']} — {item['reason']}")
    lines += ["", "## Sources", ""]
    for i, citation in enumerate(brief["citations"], start=1):
        published = citation.get("published_date") or "date unknown"
        lines.append(
            f"{i}. {citation.get('title', citation['url'])} — "
            f"{citation['url']} (published {published})")
    lines += [
        "",
        "---",
        "_Brief produced by SAKSI (Track T3, Agentware Hackathon 2026). "
        "Citations mean \"this source states X on date T\", not a guarantee "
        "that X is true._",
        "",
    ]
    return "\n".join(lines)


def write_brief(workdir: str | Path, run_id: str, brief: dict) -> dict:
    """Validate, secret-scan, and write brief.md + brief.json. Returns paths."""
    errors = guardrails.validate_brief(brief)
    if errors:
        raise BriefWriteError(f"brief schema validation failed: {errors}")
    markdown = render_markdown(brief)
    json_text = json.dumps(brief, indent=2, ensure_ascii=False)
    for label, text in (("brief.md", markdown), ("brief.json", json_text)):
        findings = guardrails.scan_for_secrets(text)
        if findings:
            raise BriefWriteError(
                f"secret scan flagged {label}: {findings}")

    out_dir = Path(workdir) / "outputs" / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / "brief.md"
    json_path = out_dir / "brief.json"
    md_path.write_text(markdown, encoding="utf-8")
    json_path.write_text(json_text, encoding="utf-8")
    return {"brief_md": str(md_path), "brief_json": str(json_path),
            "written_at": utc_now_iso()}
