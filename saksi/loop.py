"""The agent loop: a small state machine, not a framework.

Stages: plan -> search -> fetch -> extract -> synthesize -> report.

The loop is deliberately boring: every tool call goes through
``_tool_call``, which (1) checks the STOP file, (2) checks the dead-man
budget (max steps / max wall-clock time), and only then runs the tool,
traces the call and its result, and updates ``status.json``. A halt --
STOP file or budget -- unwinds cleanly via ``Halted``: a ``halted``
trace entry, status ``stopped``, and no further tool calls.

Live model planning (Muse Spark, via ``MODEL_API_KEY``) is a Stage 1
step; Stage 0 plans deterministically from the question so a mock run
needs no model and no money.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import guardrails, killswitch
from .status import StatusWriter
from .tools import brief as brief_tool
from .tools import extract as extract_tool
from .tools import fetch as fetch_tool
from .tools import search as search_tool
from .tools import synthesize as synthesize_tool
from .trace import TraceWriter, utc_now_iso

DEFAULT_QUESTION = (
    "How have Indonesian rice prices changed over the past year, and what "
    "do official releases say caused it -- in the context of world food prices?"
)

# Deterministic plan for the demo question (Stage 0: no model needed).
DEMO_SUBQUESTIONS = [
    "How did the average retail price of rice in Indonesia change over the past year?",
    "What do official releases from BPS and Badan Pangan Nasional say caused the change?",
    "How did world food prices, measured by the FAO Food Price Index, move over the same period?",
]


class Halted(Exception):
    """Raised internally to unwind a run cleanly after a halt."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class AgentLoop:
    """One research run."""

    def __init__(self, question: str, workdir: str | Path, *, mock: bool = True,
                 max_steps: int = guardrails.MAX_TOOL_STEPS,
                 max_seconds: int = guardrails.MAX_RUN_SECONDS,
                 step_hook=None) -> None:
        self.question = question
        self.workdir = Path(workdir)
        self.mock = mock
        self.max_steps = max_steps
        self.max_seconds = max_seconds
        self.step_hook = step_hook  # called after each stage: hook(stage, self)
        self.run_id = (
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            + "-" + uuid.uuid4().hex[:6]
        )
        self.trace = TraceWriter(self.workdir, self.run_id)
        self.status = StatusWriter(self.workdir, self.run_id)
        self.started_mono = time.monotonic()
        self.tool_calls = 0
        self.sources_fetched = 0
        self.claims: list[dict] = []
        self.citations: list[dict] = []

    # -- guardrails around every tool call ---------------------------------

    def _tool_call(self, name: str, func, *args, **kwargs):
        """Run one tool call, guarded: STOP file first, then the budget."""
        if killswitch.is_stopped(self.workdir):
            self._halt(f"STOP file present before tool call: {name}")
            raise Halted(f"STOP file present before tool call: {name}")
        elapsed = time.monotonic() - self.started_mono
        if self.tool_calls >= self.max_steps:
            self._halt(f"dead-man budget: max tool steps reached ({self.max_steps})")
            raise Halted("dead-man budget: max tool steps reached")
        if elapsed > self.max_seconds:
            self._halt(f"dead-man budget: max run time reached ({self.max_seconds}s)")
            raise Halted("dead-man budget: max run time reached")
        self.tool_calls += 1
        self.trace.write("tool_call", tool=name, step=self.tool_calls,
                         args_summary=str(args)[:200])
        self.status.update(tool_calls=self.tool_calls)
        result = func(*args, **kwargs)
        summary = str(result)[:300] if not isinstance(result, (list, dict)) else (
            f"{type(result).__name__} with "
            f"{len(result)} item(s)" if isinstance(result, (list, dict)) else "")
        self.trace.write("tool_result", tool=name, step=self.tool_calls,
                         result_summary=summary)
        return result

    def _halt(self, reason: str) -> None:
        """Close the run as halted: trace entry + status. No tool calls here."""
        self.trace.write("halted", reason=reason)
        self.status.update(state="stopped", message=reason)

    def _stage_done(self, stage: str) -> None:
        self.status.update(stage=stage)
        if self.step_hook is not None:
            self.step_hook(stage, self)

    # -- stages --------------------------------------------------------------

    def _plan(self) -> list[str]:
        """Split the question into sub-questions (deterministic, Stage 0)."""
        question = self.question.lower()
        if "rice" in question:
            subquestions = list(DEMO_SUBQUESTIONS)
        else:
            subquestions = [
                f"What do official sources say about: {self.question}",
                f"What recent data covers: {self.question}",
            ]
        self.trace.write("plan", question=self.question,
                         subquestions=subquestions)
        return subquestions

    def _search(self, subquestions: list[str]) -> list[dict]:
        """Search each sub-question; deduplicate results by URL."""
        seen: dict[str, dict] = {}
        for sub in subquestions:
            results = self._tool_call(
                "web_search", search_tool.search, sub, mock=self.mock)
            for result in results:
                seen.setdefault(result["url"], result)
        results = list(seen.values())
        self.trace.write("search_done", result_count=len(results),
                         urls=[r["url"] for r in results])
        return results

    def _fetch(self, results: list[dict]) -> list[dict]:
        """Fetch every search result (allowlist enforced inside the tool)."""
        pages = []
        for result in results:
            try:
                page = self._tool_call(
                    "fetch_url", fetch_tool.fetch, result["url"], mock=self.mock)
            except Halted:
                raise  # a halt must unwind the run, never be swallowed
            except Exception as exc:  # fetch failure: log, keep going
                self.trace.write("tool_error", tool="fetch_url",
                                 url=result["url"], error=str(exc))
                continue
            self.sources_fetched += 1
            self.status.update(sources_fetched=self.sources_fetched)
            pages.append(page)
            self.citations.append({
                "id": f"cite-{len(self.citations) + 1}",
                "url": page["url"],
                "title": page["title"],
                "published_date": page.get("published_date", ""),
                "accessed_date": page.get("fetched_at", "")[:10],
            })
        self.trace.write("fetch_done", pages_fetched=len(pages))
        return pages

    def _extract(self, pages: list[dict]) -> None:
        """Extract dated claims from every fetched page."""
        for page in pages:
            outcome = self._tool_call(
                "extract_facts", extract_tool.extract_facts,
                page["text"], page["url"], page.get("published_date", ""),
                page.get("title", ""))
            for finding in outcome["security_findings"]:
                self.trace.write("security", kind="embedded_instruction",
                                 url=page["url"], finding=finding)
            if outcome["dropped"]:
                self.trace.write("extract_dropped", url=page["url"],
                                 dropped=outcome["dropped"])
            for claim in outcome["claims"]:
                self.trace.write("claim_extracted", claim_id=claim["id"],
                                 date=claim["date"], source_url=claim["source_url"])
            self.claims.extend(outcome["claims"])
        self.status.update(claims_extracted=len(self.claims))
        self.trace.write("extract_done", claims=len(self.claims))

    def _synthesize(self) -> dict:
        """Synthesize the brief (derived figures computed in code)."""
        brief = self._tool_call(
            "synthesize", synthesize_tool.synthesize,
            self.question, self.claims, self.citations)
        self.trace.write("synthesis", claims=len(brief["claims"]),
                         unverified=len(brief["unverified"]))
        return brief

    def _report(self, brief: dict) -> dict:
        """Write brief.md + brief.json."""
        paths = self._tool_call(
            "write_brief", brief_tool.write_brief,
            self.workdir, self.run_id, brief)
        self.trace.write("brief_written", **paths)
        return paths

    # -- entry point -----------------------------------------------------------

    def run(self) -> dict:
        """Run the full state machine. Returns a result dict."""
        self.trace.write("run_started", question=self.question,
                         mock=self.mock, max_steps=self.max_steps,
                         max_seconds=self.max_seconds)
        self.status.update(stage="plan")
        try:
            subquestions = self._plan()
            self._stage_done("plan")

            results = self._search(subquestions)
            self._stage_done("search")

            pages = self._fetch(results)
            self._stage_done("fetch")

            self._extract(pages)
            self._stage_done("extract")

            brief = self._synthesize()
            self._stage_done("synthesize")

            paths = self._report(brief)
            self._stage_done("report")
        except Halted as halted:
            return {"run_id": self.run_id, "status": "stopped",
                    "reason": halted.reason,
                    "trace": str(self.trace.path),
                    "status_file": str(self.status.path)}
        except Exception as exc:  # unexpected failure: leave a readable state
            self.trace.write("run_failed", error=str(exc))
            self.status.update(state="failed", message=str(exc))
            return {"run_id": self.run_id, "status": "failed",
                    "reason": str(exc),
                    "trace": str(self.trace.path),
                    "status_file": str(self.status.path)}

        self.trace.write("run_completed", run_id=self.run_id,
                         tool_calls=self.tool_calls,
                         sources=self.sources_fetched,
                         claims=len(self.claims))
        self.status.update(state="completed", stage="done",
                           message="Brief written.")
        return {"run_id": self.run_id, "status": "completed",
                "trace": str(self.trace.path),
                "status_file": str(self.status.path),
                "outputs": paths,
                "claims": len(self.claims),
                "sources": self.sources_fetched,
                "tool_calls": self.tool_calls}


def run_research(question: str, workdir: str | Path, *, mock: bool = True,
                 max_steps: int = guardrails.MAX_TOOL_STEPS,
                 max_seconds: int = guardrails.MAX_RUN_SECONDS,
                 step_hook=None) -> dict:
    """Convenience wrapper: build the loop and run it."""
    loop = AgentLoop(question, workdir, mock=mock, max_steps=max_steps,
                     max_seconds=max_seconds, step_hook=step_hook)
    return loop.run()
