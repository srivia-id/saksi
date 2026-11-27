"""Append-only JSONL audit trail.

Every event of a run is written here, one JSON object per line, as it
happens -- never rewritten at the end, so a run killed mid-flight still
leaves a readable last state. The agent has no tool that can modify or
delete a trace file; it can only append.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


def utc_now_iso() -> str:
    """Current UTC time as an ISO-8601 string (seconds precision, Z suffix)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TraceWriter:
    """Writes trace entries for one run to ``traces/<run_id>.jsonl``."""

    def __init__(self, workdir: str | Path, run_id: str) -> None:
        self.workdir = Path(workdir)
        self.run_id = run_id
        self.path = self.workdir / "traces" / f"{run_id}.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, event: str, **detail) -> dict:
        """Append one entry and return it."""
        entry = {"ts": utc_now_iso(), "run_id": self.run_id, "event": event}
        entry.update(detail)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def read_all(self) -> list[dict]:
        """Read back every entry (used by tests and the demo)."""
        if not self.path.exists():
            return []
        entries = []
        with self.path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    entries.append(json.loads(line))
        return entries
