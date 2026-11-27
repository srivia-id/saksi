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

    python -m saksi --watch
        Deadline/release watch mode. STUB in Stage 0 (arrives in Stage 2).

    python -m saksi --question "..."            (no --mock)
        Live mode: needs MODEL_API_KEY in .env. Stage 1 stub -- the live
        search/fetch providers are not wired yet, so this exits with a
        clear error instead of pretending to work.

Options:
    --max-steps N      dead-man budget: max tool calls per run (default 40)
    --timeout SECONDS  dead-man budget: max wall-clock seconds (default 600)
    --workdir DIR      working directory (default: current directory)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import killswitch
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
                        help="deadline/release watch mode (Stage 2 stub)")
    parser.add_argument("--create-stop", action="store_true",
                        help="create the STOP file and exit (halts a running agent)")
    parser.add_argument("--max-steps", type=int, default=40,
                        help="dead-man budget: max tool calls per run")
    parser.add_argument("--timeout", type=int, default=600,
                        help="dead-man budget: max wall-clock seconds per run")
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
        print("Watch mode (deadline/release monitoring) arrives in Stage 2.")
        print("It is not implemented in this Stage 0 skeleton.")
        return 2

    question = args.question or DEFAULT_QUESTION
    _load_dotenv(workdir)

    if not args.mock:
        print("Live mode is a Stage 1 stub: the live search/fetch providers "
              "and the model call are not wired yet.")
        print("Use --mock for the free local mode.")
        return 2

    result = run_research(question, workdir, mock=True,
                          max_steps=args.max_steps,
                          max_seconds=args.timeout)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] in ("completed", "stopped") else 1


if __name__ == "__main__":
    sys.exit(main())
