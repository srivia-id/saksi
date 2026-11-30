"""The agent loop: a small state machine, not a framework.

Stages: plan -> search -> fetch -> extract -> synthesize -> report.

The loop is deliberately boring: every tool call goes through
``_tool_call``, which (1) checks the STOP file, (2) checks the dead-man
budget (max steps / max wall-clock time / max estimated tokens), and
only then runs the tool, traces the call and its result, and updates
``status.json``. A halt -- STOP file or budget -- unwinds cleanly via
``Halted``: a ``halted`` trace entry, status ``stopped``, and no further
tool calls.

Live model planning (Muse Spark, via ``MODEL_API_KEY`` +
``MODEL_API_BASE_URL``) is attempted in live mode only; any failure --
no credentials, timeout, bad reply -- falls back to the deterministic
plan below, and a mock run never calls the model.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from . import guardrails, killswitch, model as model_mod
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

# Official source pages the agent goes to directly when a web search
# returns nothing fetchable for the demo question. These are the design
# doc's own official sources (FAO world prices; Bank Indonesia's PIHPS
# national food-price panel). They are a fallback, not a replacement
# for search: they only trigger when no search result is fetchable.
SEEDED_OFFICIAL_SOURCES = [
    {
        "url": "https://www.fao.org/worldfoodsituation/foodpricesindex/en/",
        "title": "FAO — Food Price Index (seeded official source)",
        "snippet": "",
        "published_date": "",
        "provider": "seeded",
    },
    {
        "url": "https://www.bi.go.id/hargapangan/home/index",
        "title": "Bank Indonesia — PIHPS National Food Prices (seeded official source)",
        "snippet": "",
        "published_date": "",
        "provider": "seeded",
    },
]

_TOPIC_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "how",
    "what", "why", "did", "do", "does", "over", "past", "year", "with",
    "from", "have", "has", "been", "are", "is", "was", "were", "by",
    "into", "about", "that", "this", "it", "its", "as", "at", "per",
    "context", "official", "releases", "say", "caused", "changed",
}


def _topic_words(question: str) -> set[str]:
    """Content words of the question, used to keep extracted sentences on-topic.

    The demo question is in English while its sources are bilingual, so
    the Indonesian equivalents of the food/price words are added too.
    """
    words = {w for w in re.findall(r"[a-z]+", question.lower())
             if w not in _TOPIC_STOPWORDS and len(w) > 2}
    if "rice" in words:
        words |= {"beras", "harga", "pangan"}
    if "food" in words:
        words |= {"pangan"}
    return words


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
                 max_tokens: int = guardrails.MAX_TOKENS,
                 use_model: bool = True,
                 model_config: model_mod.ModelConfig | None = None,
                 step_hook=None) -> None:
        self.question = question
        self.workdir = Path(workdir)
        self.mock = mock
        self.max_steps = max_steps
        self.max_seconds = max_seconds
        self.max_tokens = max_tokens
        self.use_model = use_model
        self.model_config = model_config or model_mod.ModelConfig.from_env()
        self.step_hook = step_hook  # called after each stage: hook(stage, self)
        self.run_id = (
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            + "-" + uuid.uuid4().hex[:6]
        )
        self.trace = TraceWriter(self.workdir, self.run_id)
        self.status = StatusWriter(self.workdir, self.run_id)
        self.status.update(max_tokens=self.max_tokens, tokens_used=0)
        self.started_mono = time.monotonic()
        self.tool_calls = 0
        self.tokens_used = 0
        self.sources_fetched = 0
        self.claims: list[dict] = []
        self.citations: list[dict] = []
        self.coverage_notes: list[dict] = []
        self.topic_words = _topic_words(question)
        # Hosts whose direct fetch failed (for the coverage notes).
        self._failed_fetch: dict[str, str] = {}
        # Hosts whose figures were still recovered via search snippets.
        self._snippet_hosts: set[str] = set()
        # Normalised claim texts already kept (cross-source dedup: the
        # same wire story republished by several outlets is one claim).
        self._seen_claim_texts: set[str] = set()

    # -- guardrails around every tool call ---------------------------------

    @staticmethod
    def _result_tokens(result) -> int:
        """Estimated tokens in a tool result (chars/4 over its JSON form)."""
        if isinstance(result, str):
            return guardrails.estimate_tokens(result)
        return guardrails.estimate_tokens(
            json.dumps(result, default=str, ensure_ascii=False))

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
        if self.tokens_used >= self.max_tokens:
            self._halt(
                f"dead-man budget: max tokens reached "
                f"({self.tokens_used}/{self.max_tokens})")
            raise Halted("dead-man budget: max tokens reached")
        self.tool_calls += 1
        self.trace.write("tool_call", tool=name, step=self.tool_calls,
                         args_summary=str(args)[:200])
        self.status.update(tool_calls=self.tool_calls)
        result = func(*args, **kwargs)
        self.tokens_used += self._result_tokens(result)
        self.status.update(tokens_used=self.tokens_used)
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
        """Split the question into sub-questions.

        Live mode with a configured model asks the model; anything else
        (mock mode, no credentials, any model failure) uses the
        deterministic plan below. The deterministic plan is the fallback,
        not a second-class path: a mock run needs no model and no money.
        """
        question = self.question.lower()
        if "rice" in question:
            fallback = list(DEMO_SUBQUESTIONS)
        else:
            fallback = [
                f"What do official sources say about: {self.question}",
                f"What recent data covers: {self.question}",
            ]
        subquestions = fallback
        if self.use_model and not self.mock:
            subquestions, used, tokens, reason = model_mod.plan_subquestions(
                self.question, fallback, self.model_config)
            self.tokens_used += tokens
            self.status.update(tokens_used=self.tokens_used)
            self.trace.write("model_plan" if used else "model_fallback",
                             used_model=used, tokens=tokens, reason=reason)
        self.trace.write("plan", question=self.question,
                         subquestions=subquestions)
        return subquestions

    def _search(self, subquestions: list[str]) -> list[dict]:
        """Search each sub-question; deduplicate results by URL."""
        seen: dict[str, dict] = {}
        for sub in subquestions:
            results = self._tool_call(
                "web_search", search_tool.search, sub, mock=self.mock)
            if not results:
                self.trace.write("search_empty", subquestion=sub)
            for result in results:
                seen.setdefault(result["url"], result)
        results = list(seen.values())
        if not self.mock and "rice" in self.question.lower():
            fetchable = [r for r in results if self._is_fetchable(r["url"])]
            if not fetchable:
                # No search result can be fetched directly: go to the
                # design doc's official source pages for this question.
                for seed in SEEDED_OFFICIAL_SOURCES:
                    seen.setdefault(seed["url"], seed)
                results = list(seen.values())
                self.trace.write(
                    "seeded_sources",
                    reason="no fetchable search result for the demo question",
                    urls=[s["url"] for s in SEEDED_OFFICIAL_SOURCES])
        self.trace.write("search_done", result_count=len(results),
                         urls=[r["url"] for r in results])
        return results

    @staticmethod
    def _is_fetchable(url: str, mock: bool = False) -> bool:
        """True when fetch_url would accept this URL (allowlisted domain)."""
        try:
            guardrails.validate_url(url, mock=mock)
            return True
        except guardrails.GuardrailError:
            return False

    def _fetch(self, results: list[dict]) -> list[dict]:
        """Fetch every search result (allowlist enforced inside the tool).

        A fetch that would certainly fail the allowlist does not spend a
        dead-man budget step: the refusal is deterministic and local,
        and the snippet path covers the figures instead. (Stage 5: the
        30 Nov live run burned its whole 40-step budget on 13 refused
        fetches + snippet extractions and halted before synthesis.)
        The refusal is still recorded — as a ``fetch_skipped`` trace
        event and a coverage note — so nothing is silently dropped.
        """
        pages = []
        for result in results:
            if not self._is_fetchable(result["url"], mock=self.mock):
                host = urlparse(result["url"]).hostname or result["url"]
                self._failed_fetch.setdefault(
                    host, f"domain not on the fetch allowlist: {host}")
                self.trace.write(
                    "fetch_skipped", url=result["url"],
                    reason="domain not on the fetch allowlist")
                continue
            try:
                page = self._tool_call(
                    "fetch_url", fetch_tool.fetch, result["url"], mock=self.mock)
            except Halted:
                raise  # a halt must unwind the run, never be swallowed
            except Exception as exc:  # fetch failure: log, keep going
                self.trace.write("tool_error", tool="fetch_url",
                                 url=result["url"], error=str(exc))
                host = urlparse(result["url"]).hostname or result["url"]
                self._failed_fetch.setdefault(host, str(exc))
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

    def _extract_snippets(self, results: list[dict],
                          fetched_urls: set[str]) -> list[dict]:
        """Extract claims from search snippets of results never fetched.

        A result is never fetched when its domain is outside the fetch
        allowlist (secondary reporting) or its fetch failed (e.g. a site
        that refuses automated clients). The snippet is still citable
        page text, so dated, numeric, on-topic sentences in it become
        ``medium``-confidence claims that cite the article itself -- the
        brief never presents them as the official release.
        """
        pages = []
        for result in results:
            url = result["url"]
            snippet = (result.get("snippet") or "").strip()
            if url in fetched_urls or not snippet:
                continue
            page = {
                "url": url,
                "title": result.get("title", url),
                "text": snippet,
                "published_date": result.get("published_date", ""),
                "fetched_at": utc_now_iso(),
                "bytes": len(snippet.encode("utf-8")),
                "provider": result.get("provider", "") + "+snippet",
            }
            # Snippet extraction is a tool call like any other: it goes
            # through _tool_call so the STOP file and the dead-man budget
            # are checked before it runs.
            outcome = self._tool_call(
                "extract_facts", extract_tool.extract_facts,
                page["text"], page["url"], page.get("published_date", ""),
                page.get("title", ""), self.topic_words)
            for finding in outcome["security_findings"]:
                self.trace.write("security", kind="embedded_instruction",
                                 url=page["url"], finding=finding)
            if outcome["dropped"]:
                self.trace.write("extract_dropped", url=page["url"],
                                 dropped=outcome["dropped"])
            if not outcome["claims"]:
                continue
            pages.append(page)
            self._snippet_hosts.add(urlparse(url).hostname or url)
            self.citations.append({
                "id": f"cite-{len(self.citations) + 1}",
                "url": page["url"],
                "title": page["title"],
                "published_date": page.get("published_date", ""),
                "accessed_date": page.get("fetched_at", "")[:10],
            })
            self.trace.write("snippet_claims", url=url,
                             claims=len(outcome["claims"]))
        return pages

    def _extract(self, pages: list[dict]) -> None:
        """Extract dated claims from every fetched page.

        The same wire story republished by several outlets is one claim:
        claims are deduplicated by normalised text across all pages,
        keeping the first occurrence.
        """
        for page in pages:
            outcome = self._tool_call(
                "extract_facts", extract_tool.extract_facts,
                page["text"], page["url"], page.get("published_date", ""),
                page.get("title", ""), self.topic_words)
            for finding in outcome["security_findings"]:
                self.trace.write("security", kind="embedded_instruction",
                                 url=page["url"], finding=finding)
            if outcome["dropped"]:
                self.trace.write("extract_dropped", url=page["url"],
                                 dropped=outcome["dropped"])
            for claim in outcome["claims"]:
                normalised = re.sub(
                    r"[^a-z0-9 ]+", " ",
                    claim["text"].lower().replace("–", "-").replace("—", "-"))
                normalised = " ".join(normalised.split())
                if normalised in self._seen_claim_texts:
                    self.trace.write("claim_duplicate", claim_id=claim["id"],
                                     source_url=claim["source_url"])
                    continue
                self._seen_claim_texts.add(normalised)
                self.trace.write("claim_extracted", claim_id=claim["id"],
                                 date=claim["date"], source_url=claim["source_url"])
                self.claims.append(claim)
        self.status.update(claims_extracted=len(self.claims))
        self.trace.write("extract_done", claims=len(self.claims))

    def _synthesize(self) -> dict:
        """Synthesize the brief (derived figures computed in code)."""
        # Coverage notes only for hosts whose figures were NOT recovered
        # via snippets -- one note per host, not one per failed URL.
        self.coverage_notes = [
            {
                "text": f"Direct fetch of {host} failed; no figures from "
                        "that source could be verified in this run.",
                "reason": error,
            }
            for host, error in sorted(self._failed_fetch.items())
            if host not in self._snippet_hosts
        ]
        brief = self._tool_call(
            "synthesize", synthesize_tool.synthesize,
            self.question, self.claims, self.citations, self.coverage_notes)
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
                         max_seconds=self.max_seconds,
                         max_tokens=self.max_tokens)
        self.status.update(stage="plan")
        try:
            subquestions = self._plan()
            self._stage_done("plan")

            results = self._search(subquestions)
            self._stage_done("search")

            pages = self._fetch(results)
            self._stage_done("fetch")

            snippet_pages = self._extract_snippets(
                results, {page["url"] for page in pages})
            self._stage_done("snippets")

            self._extract(pages + snippet_pages)
            self._stage_done("extract")

            brief = self._synthesize()
            self._stage_done("synthesize")

            paths = self._report(brief)
            self._stage_done("report")
        except Halted as halted:
            return {"run_id": self.run_id, "status": "stopped",
                    "reason": halted.reason,
                    "trace": str(self.trace.path),
                    "status_file": str(self.status.path),
                    "tool_calls": self.tool_calls,
                    "tokens_used": self.tokens_used}
        except Exception as exc:  # unexpected failure: leave a readable state
            self.trace.write("run_failed", error=str(exc))
            self.status.update(state="failed", message=str(exc))
            return {"run_id": self.run_id, "status": "failed",
                    "reason": str(exc),
                    "trace": str(self.trace.path),
                    "status_file": str(self.status.path),
                    "tool_calls": self.tool_calls,
                    "tokens_used": self.tokens_used}

        self.trace.write("run_completed", run_id=self.run_id,
                         tool_calls=self.tool_calls,
                         tokens_used=self.tokens_used,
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
                "tool_calls": self.tool_calls,
                "tokens_used": self.tokens_used}


def run_research(question: str, workdir: str | Path, *, mock: bool = True,
                 max_steps: int = guardrails.MAX_TOOL_STEPS,
                 max_seconds: int = guardrails.MAX_RUN_SECONDS,
                 max_tokens: int = guardrails.MAX_TOKENS,
                 use_model: bool = True,
                 model_config: model_mod.ModelConfig | None = None,
                 step_hook=None) -> dict:
    """Convenience wrapper: build the loop and run it."""
    loop = AgentLoop(question, workdir, mock=mock, max_steps=max_steps,
                     max_seconds=max_seconds, max_tokens=max_tokens,
                     use_model=use_model, model_config=model_config,
                     step_hook=step_hook)
    return loop.run()
