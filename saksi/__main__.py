"""CLI: ``python -m saksi``.

Usage:
    python -m saksi --mock [--question "..."]
        Run one full research run in mock mode (default question: the
        demo food-security brief). Free, no network, no API key needed.

    python -m saksi --mock --question "your research question"
        Same, with a custom question.

    python -m saksi --create-stop
        Create the STOP file in the working directory; a running agent
        halts cleanly before its next tool call.

    python -m saksi --watch [--mock] [--interval S] [--cycles N]
        Deadline/release watch mode (Stage 2): one check cycle over
        calendar.json (calendar.mock.json with --mock) — fetch each
        entry's official source page, compare with the last-seen state,
        and report only changes (released / changed). Silent when
        nothing changed; every cycle is logged to watch_log.jsonl.

    python -m saksi --question "..."            (no --mock)
        Live mode: ``python -m saksi --question "..."`` runs the same
        state machine against live sources -- Keenable search (keyless
        public endpoint unless ``KEENABLE_API_KEY`` is set) with a
        DuckDuckGo fallback, direct fetch of allowlisted official pages,
        and snippet extraction for sources that cannot be fetched.
        Planning tries the live model call when ``MODEL_API_KEY`` +
        ``MODEL_API_BASE_URL`` are set in ``.env`` (Muse Spark,
        OpenAI-compatible endpoint); any failure falls back to the
        deterministic plan, and ``--no-model`` forces the deterministic
        plan. Mock mode (``--mock``) never calls the model.

    python -m saksi --question "..."            (live mode)
        Live run. Needs network; free, no API key required.

Options:
    --max-steps N      dead-man budget: max tool calls per run (default 40)
    --timeout SECONDS  dead-man budget: max wall-clock seconds (default 600)
    --max-tokens N     dead-man budget: max estimated tokens per run
                       (default 250000)
    --no-model         never call the model for planning, even when
                       credentials are configured (deterministic plan)
    --workdir DIR      working directory (default: current directory)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import guardrails, killswitch, watch as watch_mode
from .loop import DEFAULT_QUESTION, run_research


def _load_dotenv(workdir: Path) -> None:
    """Load ``.env`` into the process environment (stdlib only).

    Only sets variables that are not already set. Never prints values.
    """
    env_path = workdir / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="saksi",
        description="SAKSI -- autonomous research agent (Track T3, Agentware 2026).")
    parser.add_argument("--mock", action="store_true",
                        help="mock mode: local sample sources, no network, free")
    parser.add_argument("--question", default=None,
                        help="research question (default: demo food-security question)")
    parser.add_argument("--watch", action="store_true",
                        help="deadline/release watch mode (Stage 2): check the "
                             "watch calendar, report only changes")
    parser.add_argument("--calendar", default=None,
                        help="watch calendar JSON (default: calendar.json, "
                             "or calendar.mock.json with --mock)")
    parser.add_argument("--interval", type=int, default=0,
                        help="watch mode: seconds between cycles (default 0: "
                             "a single cycle)")
    parser.add_argument("--cycles", type=int, default=1,
                        help="watch mode: number of cycles to run (default 1)")
    parser.add_argument("--create-stop", action="store_true",
                        help="create the STOP file and exit (halts a running agent)")
    parser.add_argument("--max-steps", type=int, default=40,
                        help="dead-man budget: max tool calls per run")
    parser.add_argument("--timeout", type=int, default=600,
                        help="dead-man budget: max wall-clock seconds per run")
    parser.add_argument("--max-tokens", type=int,
                        default=guardrails.MAX_TOKENS,
                        help="dead-man budget: max estimated tokens per run")
    parser.add_argument("--no-model", action="store_true",
                        help="never call the model for planning; use the "
                             "deterministic plan even when credentials exist")
    parser.add_argument("--workdir", default=".",
                        help="working directory (default: current directory)")
    args = parser.parse_args(argv)

    workdir = Path(args.workdir).resolve()

    if args.create_stop:
        path = killswitch.create_stop_file(workdir)
        print(f"STOP file created: {path}")
        print("A running SAKSI agent in this directory will halt cleanly "
              "before its next tool call.")
        return 0

    if args.watch:
        try:
            summaries = watch_mode.run_watch(
                workdir, mock=args.mock,
                calendar_path=args.calendar,
                max_steps=args.max_steps, max_seconds=args.timeout,
                max_tokens=args.max_tokens,
                interval_seconds=args.interval, cycles=args.cycles)
        except watch_mode.WatchError as exc:
            print(f"watch error: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(summaries, indent=2))
        changes = sum(len(s["changes"]) for s in summaries)
        failed = sum(len(s["failures"]) for s in summaries)
        if changes:
            print(f"\nCHANGES: {changes} change(s) detected — see above.")
        elif failed:
            print(f"\nNo changes. {failed} check(s) failed — see watch_log.jsonl.")
        else:
            print("\nNo changes detected.")
        return 0 if all(s["status"] in ("completed", "stopped")
                        for s in summaries) else 1

    question = args.question or DEFAULT_QUESTION
    _load_dotenv(workdir)

    result = run_research(question, workdir, mock=args.mock,
                          max_steps=args.max_steps,
                          max_seconds=args.timeout,
                          max_tokens=args.max_tokens,
                          use_model=not args.no_model)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] in ("completed", "stopped") else 1


if __name__ == "__main__":
    sys.exit(main())
