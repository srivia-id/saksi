"""Deadline / release watch mode (Stage 2).

A watch calendar (``calendar.json``) lists real, public entries from
official sources: BPS data releases, LPDP / Kemendikbudristek
scholarship deadlines, and BMKG periodic outlooks. One watch cycle
checks every entry's official source page and reports only changes:

* ``baseline`` -- first sighting; state is recorded, nothing reported.
* ``unchanged`` -- the source page is byte-identical to last check.
* ``changed`` -- the page changed (which watched keywords appeared or
  disappeared is recorded).
* ``released`` -- the expected date has arrived AND every release
  keyword is present on the source page.
* ``released_via_search`` -- the page cannot be fetched (e.g. BPS
  refuses automated clients) but a search returns an official-host
  result matching every release keyword on/after the expected date.
* ``check_failed`` -- fetch failed and the search fallback found no
  official confirmation. A failure is recorded, never mistaken for a
  change, and the previous state is kept.

Silence is the point: a cycle with no change reports "no changes" and
leaves only its trace in ``watch_log.jsonl``. Every cycle is recorded
in full there, and the last-seen state lives in ``watch_state.json``
(local runtime state, never committed).

Safety: watch mode only reads public pages and writes the agent's own
calendar state and log. It sends no messages, spends no money, and
respects the STOP file and the dead-man budget (steps / time / tokens)
before every tool call.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from . import guardrails, killswitch
from .status import StatusWriter
from .tools import fetch as fetch_tool
from .tools import search as search_tool
from .trace import TraceWriter, utc_now_iso

DEFAULT_CALENDAR = "calendar.json"
DEFAULT_MOCK_CALENDAR = "calendar.mock.json"
STATE_FILENAME = "watch_state.json"
LOG_FILENAME = "watch_log.jsonl"

ENTRY_KINDS = ("data_release", "deadline", "announcement", "outlook")
OUTCOMES = ("baseline", "unchanged", "changed", "released",
            "released_via_search", "check_failed", "skipped")


class WatchError(RuntimeError):
    """The calendar is invalid or a watch cycle cannot run."""


class WatchHalted(Exception):
    """Raised internally to unwind a watch cycle cleanly after a halt."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --- Calendar --------------------------------------------------------------

def _validate_date(value: str | None, field: str, entry_id: str) -> None:
    if value is None:
        return
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise WatchError(
            f"calendar entry {entry_id!r}: {field} is not YYYY-MM-DD: {value!r}")


def validate_entry(entry: dict) -> list[str]:
    """Validate one calendar entry. Returns errors (empty = valid)."""
    errors = []
    if not isinstance(entry, dict):
        return ["calendar entry is not an object"]
    entry_id = entry.get("id", "?")
    for field in ("id", "topic", "kind", "source", "url", "check_url",
                  "timezone"):
        if not entry.get(field):
            errors.append(f"entry {entry_id!r} missing required field: {field}")
    if entry.get("kind") not in ENTRY_KINDS:
        errors.append(
            f"entry {entry_id!r}: kind must be one of {ENTRY_KINDS}, "
            f"got {entry.get('kind')!r}")
    try:
        _validate_date(entry.get("expected_date"), "expected_date", entry_id)
    except WatchError as exc:
        errors.append(str(exc))
    tz = entry.get("timezone", "")
    if tz:
        try:
            ZoneInfo(tz)
        except Exception:
            errors.append(f"entry {entry_id!r}: unknown timezone: {tz!r}")
    keywords = entry.get("keywords", [])
    if not isinstance(keywords, list) or any(
            not isinstance(kw, str) for kw in keywords):
        errors.append(f"entry {entry_id!r}: keywords must be a list of strings")
    for field in ("url", "check_url"):
        url = entry.get(field, "")
        if url:
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https", "mock"):
                errors.append(
                    f"entry {entry_id!r}: {field} has unsupported scheme: {url!r}")
    return errors


def load_calendar(path: str | Path) -> list[dict]:
    """Load and validate a watch calendar. Returns the entry list."""
    path = Path(path)
    if not path.exists():
        raise WatchError(f"calendar file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise WatchError(f"calendar file is not valid JSON: {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise WatchError(f"calendar must be an object with an 'entries' list: {path}")
    entries = data["entries"]
    seen_ids: set[str] = set()
    errors: list[str] = []
    for entry in entries:
        errors.extend(validate_entry(entry))
        entry_id = entry.get("id") if isinstance(entry, dict) else None
        if entry_id in seen_ids:
            errors.append(f"duplicate calendar entry id: {entry_id!r}")
        seen_ids.add(entry_id)
    if errors:
        raise WatchError("invalid calendar:\n" + "\n".join(errors))
    return entries


# --- Content fingerprint -----------------------------------------------------

def normalize_text(text: str) -> str:
    """Collapse whitespace so trivial layout changes do not look like edits."""
    return " ".join(text.split())


def content_hash(text: str) -> str:
    """SHA-256 of the whitespace-normalised page text."""
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def keywords_present(text: str, keywords: list[str]) -> list[str]:
    """Which watched keywords appear in *text* (case-insensitive)."""
    haystack = normalize_text(text).lower()
    return [kw for kw in keywords if kw.lower() in haystack]


def _today_in(tz_name: str) -> str:
    return datetime.now(ZoneInfo(tz_name)).strftime("%Y-%m-%d")


# --- State + log ---------------------------------------------------------------

def _load_state(workdir: Path) -> dict:
    path = workdir / STATE_FILENAME
    if not path.exists():
        return {"version": 1, "entries": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {"version": 1, "entries": {}}
    if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
        return {"version": 1, "entries": {}}
    return data


def _save_state(workdir: Path, state: dict) -> None:
    path = workdir / STATE_FILENAME
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False),
                   encoding="utf-8")
    tmp.replace(path)


class WatchLog:
    """Append-only JSONL watch log (one file, every cycle, every entry)."""

    def __init__(self, workdir: str | Path) -> None:
        self.path = Path(workdir) / LOG_FILENAME

    def write(self, event: str, **detail) -> dict:
        entry = {"ts": utc_now_iso(), "event": event}
        entry.update(detail)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry


# --- One watch cycle -----------------------------------------------------------

class WatchCycle:
    """One check cycle over every calendar entry."""

    def __init__(self, workdir: str | Path, entries: list[dict], *,
                 mock: bool = True,
                 max_steps: int = guardrails.MAX_TOOL_STEPS,
                 max_seconds: int = guardrails.MAX_RUN_SECONDS,
                 max_tokens: int = guardrails.MAX_TOKENS) -> None:
        self.workdir = Path(workdir)
        self.entries = entries
        self.mock = mock
        self.max_steps = max_steps
        self.max_seconds = max_seconds
        self.max_tokens = max_tokens
        self.cycle_id = (
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            + "-" + uuid.uuid4().hex[:6]
        )
        self.trace = TraceWriter(self.workdir, f"watch-{self.cycle_id}")
        self.status = StatusWriter(self.workdir, f"watch-{self.cycle_id}")
        self.status.update(max_tokens=self.max_tokens, tokens_used=0)
        self.log = WatchLog(self.workdir)
        self.state = _load_state(self.workdir)
        self.tool_calls = 0
        self.tokens_used = 0
        self.started_mono = time.monotonic()
        self._fetch_cache: dict[str, dict | None] = {}

    # -- budget / stop ----------------------------------------------------

    def _guard(self) -> None:
        """STOP file + dead-man budget, checked before every tool call."""
        if killswitch.is_stopped(self.workdir):
            raise WatchHalted("STOP file present")
        if self.tool_calls >= self.max_steps:
            raise WatchHalted(
                f"dead-man budget exhausted: {self.tool_calls} tool calls")
        if time.monotonic() - self.started_mono >= self.max_seconds:
            raise WatchHalted(
                f"dead-man budget exhausted: {self.max_seconds}s wall clock")
        if self.tokens_used >= self.max_tokens:
            raise WatchHalted(
                f"dead-man budget exhausted: {self.tokens_used} tokens")

    def _fetch(self, url: str) -> dict:
        """Fetch one URL (cached per cycle); counts as one tool call."""
        if url in self._fetch_cache:
            cached = self._fetch_cache[url]
            if cached is None:
                raise fetch_tool.FetchError(f"cached fetch failure: {url}")
            return cached
        self._guard()
        self.tool_calls += 1
        self.status.update(tool_calls=self.tool_calls)
        try:
            result = fetch_tool.fetch(url, mock=self.mock)
        except Exception as exc:
            self._fetch_cache[url] = None
            raise
        self._fetch_cache[url] = result
        self.tokens_used += guardrails.estimate_tokens(result.get("text", ""))
        self.status.update(tokens_used=self.tokens_used)
        return result

    def _search(self, query: str) -> list[dict]:
        """One web search; counts as one tool call."""
        self._guard()
        self.tool_calls += 1
        self.status.update(tool_calls=self.tool_calls)
        results = search_tool.search(query, mock=self.mock)
        self.tokens_used += guardrails.estimate_tokens(
            json.dumps(results, default=str, ensure_ascii=False))
        self.status.update(tokens_used=self.tokens_used)
        return results

    # -- release detection ------------------------------------------------

    def _is_released(self, entry: dict, text: str) -> bool:
        """True when the expected date has arrived and every release
        keyword is present in the fetched text."""
        expected = entry.get("expected_date")
        if not expected:
            return False
        if _today_in(entry["timezone"]) < expected:
            return False
        keywords = entry.get("keywords", [])
        return all(kw.lower() in normalize_text(text).lower()
                   for kw in keywords)

    def _search_for_release(self, entry: dict) -> tuple[dict | None, bool]:
        """Search fallback for an entry whose page cannot be fetched.

        Returns ``(match, searched)``. A result only counts when it
        comes from an allowlisted official domain AND its title +
        snippet contain every release keyword. The fallback is skipped
        (``searched`` False) when no query is configured or the
        expected date has not arrived — a match before the due date is
        not a release.
        """
        query = entry.get("search_query")
        if not query:
            return None, False
        expected = entry.get("expected_date")
        if expected and _today_in(entry["timezone"]) < expected:
            return None, False
        results = self._search(query)
        keywords = entry.get("keywords", [])
        for result in results:
            url = result.get("url", "")
            try:
                guardrails.validate_url(url, mock=self.mock)
            except guardrails.GuardrailError:
                continue
            haystack = (result.get("title", "") + " "
                        + result.get("snippet", "")).lower()
            if all(kw.lower() in haystack for kw in keywords):
                return result, True
        return None, True

    # -- per-entry check ---------------------------------------------------

    def check_entry(self, entry: dict) -> dict:
        """Check one entry against its official source. Returns the
        outcome record (also written to trace + watch log)."""
        entry_id = entry["id"]
        record: dict = {
            "entry_id": entry_id,
            "topic": entry["topic"],
            "source": entry["source"],
            "url": entry["url"],
            "check_url": entry["check_url"],
            "expected_date": entry.get("expected_date"),
        }
        self.status.update(stage=f"watching:{entry_id}")
        try:
            page = self._fetch(entry["check_url"])
        except WatchHalted:
            # STOP file / dead-man budget: unwind the cycle, never
            # misreport a halt as a failed check.
            raise
        except Exception as exc:
            record["fetch_error"] = str(exc)[:300]
            self.trace.write("watch_fetch_failed", entry_id=entry_id,
                             url=entry["check_url"], error=str(exc)[:300])
            match, searched = self._search_for_release(entry)
            if match is not None:
                previous = self.state["entries"].get(entry_id)
                if (previous is not None
                        and previous.get("status") == "released_via_search"
                        and previous.get("citation_url") == match["url"]):
                    record["outcome"] = "unchanged"
                    record["detail"] = (
                        "release already reported via search; same "
                        "official result as last check")
                else:
                    record["outcome"] = "released_via_search"
                    record["citation_url"] = match["url"]
                    record["citation_title"] = match.get("title", "")
                self.state["entries"][entry_id] = {
                    "status": record["outcome"],
                    "citation_url": match["url"],
                    "checked_at": utc_now_iso(),
                }
            else:
                record["outcome"] = "check_failed"
                expected = entry.get("expected_date")
                if (not searched and expected
                        and _today_in(entry["timezone"]) < expected):
                    record["detail"] = (
                        f"fetch failed; release not due until {expected}, "
                        "search fallback skipped until then; "
                        "previous state kept")
                elif not searched:
                    record["detail"] = (
                        "fetch failed and no search fallback is configured; "
                        "previous state kept")
                else:
                    record["detail"] = (
                        "fetch failed and the search fallback found no "
                        "official confirmation; previous state kept")
            self.trace.write("watch_entry_checked", **record)
            self.log.write("entry_checked", cycle_id=self.cycle_id, **record)
            return record

        text = page["text"]
        digest = content_hash(text)
        present = keywords_present(text, entry.get("keywords", []))
        previous = self.state["entries"].get(entry_id)
        record["content_hash"] = digest[:16]
        record["keywords_present"] = present
        record["fetch_bytes"] = page.get("bytes", 0)

        released_now = self._is_released(entry, text)
        previously_released = (
            previous is not None
            and previous.get("status") in ("released", "released_via_search"))
        if released_now and previously_released:
            # The release was already reported: only a page change
            # after the release is news.
            if previous.get("hash") == digest:
                record["outcome"] = "unchanged"
                record["detail"] = "release already reported; page unchanged"
            elif previous.get("hash") is None:
                record["outcome"] = "unchanged"
                record["detail"] = (
                    "release already reported via search; page now "
                    "fetchable, content recorded")
            else:
                record["outcome"] = "changed"
                old_present = set(previous.get("keywords_present", []))
                record["keywords_added"] = sorted(set(present) - old_present)
                record["keywords_removed"] = sorted(
                    old_present - set(present))
                record["previous_hash"] = (previous.get("hash") or "")[:16]
        elif released_now:
            record["outcome"] = "released"
            record["detail"] = (
                "expected date reached and every release keyword is "
                "present on the source page")
        elif previous is None:
            record["outcome"] = "baseline"
            record["detail"] = "first sighting; state recorded"
        elif previous.get("hash") == digest:
            record["outcome"] = "unchanged"
        else:
            record["outcome"] = "changed"
            old_present = set(previous.get("keywords_present", []))
            record["keywords_added"] = sorted(set(present) - old_present)
            record["keywords_removed"] = sorted(old_present - set(present))
            record["previous_hash"] = (previous.get("hash") or "")[:16]

        self.state["entries"][entry_id] = {
            "hash": digest,
            "keywords_present": present,
            "status": record["outcome"],
            "checked_at": utc_now_iso(),
            "fetch_bytes": page.get("bytes", 0),
        }
        self.trace.write("watch_entry_checked", **record)
        self.log.write("entry_checked", cycle_id=self.cycle_id, **record)
        return record

    # -- cycle ---------------------------------------------------------------

    def run(self) -> dict:
        """Run one full cycle over every entry. Returns the summary."""
        self.status.update(stage="watching", message="watch cycle started")
        self.trace.write("watch_cycle_started", cycle_id=self.cycle_id,
                         entries=len(self.entries), mock=self.mock)
        self.log.write("cycle_started", cycle_id=self.cycle_id,
                       entries=len(self.entries), mock=self.mock)
        results: list[dict] = []
        status = "completed"
        halt_reason = ""
        for entry in self.entries:
            try:
                results.append(self.check_entry(entry))
            except WatchHalted as exc:
                status = "stopped"
                halt_reason = exc.reason
                remaining = [e["id"] for e in self.entries
                             if e["id"] not in {r["entry_id"] for r in results}]
                for entry_id in remaining:
                    skipped = {"entry_id": entry_id, "outcome": "skipped",
                               "detail": f"cycle halted: {halt_reason}"}
                    results.append(skipped)
                    self.log.write("entry_checked", cycle_id=self.cycle_id,
                                   **skipped)
                self.trace.write("watch_halted", reason=halt_reason)
                break
        _save_state(self.workdir, self.state)
        counts = {outcome: sum(1 for r in results if r["outcome"] == outcome)
                  for outcome in OUTCOMES}
        changes = [r for r in results
                   if r["outcome"] in ("changed", "released",
                                        "released_via_search")]
        summary = {
            "cycle_id": self.cycle_id,
            "status": status,
            "halt_reason": halt_reason,
            "mock": self.mock,
            "entries_checked": len(results),
            "counts": counts,
            "changes": changes,
            "failures": [r for r in results if r["outcome"] == "check_failed"],
            "tool_calls": self.tool_calls,
            "tokens_used": self.tokens_used,
            "finished_at": utc_now_iso(),
        }
        self.status.update(state=status, stage="watch_complete",
                           message=(f"{len(changes)} change(s), "
                                    f"{counts['check_failed']} failed check(s)"),
                           tool_calls=self.tool_calls)
        self.trace.write("watch_cycle_finished", **summary)
        self.log.write("cycle_finished", **summary)
        return summary


# --- Entry point ---------------------------------------------------------------

def run_watch(workdir: str | Path, *, mock: bool = True,
              calendar_path: str | Path | None = None,
              max_steps: int = guardrails.MAX_TOOL_STEPS,
              max_seconds: int = guardrails.MAX_RUN_SECONDS,
              max_tokens: int = guardrails.MAX_TOKENS,
              interval_seconds: int = 0, cycles: int = 1) -> list[dict]:
    """Run *cycles* watch cycles (sleeping *interval_seconds* between
    them; a single cycle when interval is 0). Returns the summaries."""
    workdir = Path(workdir)
    if calendar_path is None:
        calendar_path = (workdir / DEFAULT_MOCK_CALENDAR if mock
                         else workdir / DEFAULT_CALENDAR)
    entries = load_calendar(calendar_path)
    summaries: list[dict] = []
    for index in range(max(1, cycles)):
        cycle = WatchCycle(workdir, entries, mock=mock,
                           max_steps=max_steps, max_seconds=max_seconds,
                           max_tokens=max_tokens)
        summary = cycle.run()
        summaries.append(summary)
        if summary["status"] == "stopped":
            break
        if index + 1 < cycles and interval_seconds > 0:
            if killswitch.is_stopped(workdir):
                break
            time.sleep(interval_seconds)
    return summaries
