"""Live run status.

A single ``status.json`` in the working directory, rewritten after every
step of a run (run id, current stage, tool-call count, sources fetched,
state). A human or a script can read it at any moment while a run is in
progress -- this is the live-monitoring surface of the agent.
"""

from __future__ import annotations

import json
from pathlib import Path

from .trace import utc_now_iso

STATES = ("running", "completed", "stopped", "failed")


class StatusWriter:
    """Maintains ``status.json`` for the current run."""

    def __init__(self, workdir: str | Path, run_id: str) -> None:
        self.workdir = Path(workdir)
        self.run_id = run_id
        self.path = self.workdir / "status.json"
        self.data: dict = {
            "run_id": run_id,
            "state": "running",
            "stage": "starting",
            "tool_calls": 0,
            "sources_fetched": 0,
            "claims_extracted": 0,
            "started_at": utc_now_iso(),
            "updated_at": utc_now_iso(),
            "message": "",
        }
        self._flush()

    def update(self, state: str | None = None, stage: str | None = None,
               message: str | None = None, **extra) -> dict:
        """Update fields and rewrite the file atomically."""
        if state is not None:
            if state not in STATES:
                raise ValueError(f"unknown state: {state!r}")
            self.data["state"] = state
        if stage is not None:
            self.data["stage"] = stage
        if message is not None:
            self.data["message"] = message
        self.data.update(extra)
        self.data["updated_at"] = utc_now_iso()
        self._flush()
        return self.data

    def _flush(self) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(self.path)
