"""Kill-switch tests: prove the agent stops, and nothing runs after.

The loop's ``step_hook`` drops the STOP file right after the ``search``
stage finishes. The tests then assert:

1. the run ends with status ``stopped`` (not ``completed``),
2. the trace contains a ``halted`` entry with a reason and timestamp,
3. no ``tool_call`` entry in the trace appears after the ``halted``
   entry — in trace ORDER, not just by timestamp, so the check does not
   depend on clock resolution,
4. no brief was written for the halted run.

The same halt contract is proven for the dead-man budget (max steps /
max seconds / max tokens), for watch mode, and for the ``stop`` command
itself (``--create-stop`` and the ``saksi-stop`` entry point).
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from saksi import killswitch, watch as watch_mode  # noqa: E402
from saksi.loop import DEFAULT_QUESTION, run_research  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _parse_ts(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")


def _trace_entries(result):
    trace_path = Path(result["trace"])
    return [json.loads(line) for line in
            trace_path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _assert_no_tool_call_after_halt(test, entries):
    """No tool_call may appear after the halted entry in trace order."""
    halted_idx = [i for i, e in enumerate(entries)
                  if e["event"] == "halted"]
    test.assertEqual(len(halted_idx), 1,
                     "exactly one halted entry expected")
    halted = entries[halted_idx[0]]
    test.assertTrue(halted.get("reason"), "halted entry needs a reason")
    after = [e for e in entries[halted_idx[0] + 1:]
             if e["event"] == "tool_call"]
    test.assertEqual(after, [], "tool calls happened after the halt")
    halt_ts = _parse_ts(halted["ts"])
    late = [e for e in entries
            if e["event"] == "tool_call" and _parse_ts(e["ts"]) > halt_ts]
    test.assertEqual(late, [],
                     "tool calls happened after the halt timestamp")


class KillSwitchTest(unittest.TestCase):
    def test_stop_mid_run_halts_before_next_tool_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            state = {"dropped": False}

            def drop_stop(stage, loop):
                if stage == "search" and not state["dropped"]:
                    (workdir / "STOP").write_text("halt\n", encoding="utf-8")
                    state["dropped"] = True

            result = run_research(DEFAULT_QUESTION, workdir, mock=True,
                                  step_hook=drop_stop)

            self.assertTrue(state["dropped"], "STOP was never dropped")
            self.assertEqual(result["status"], "stopped")
            self.assertIn("STOP", result["reason"])

            status = json.loads((workdir / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(status["state"], "stopped")

            entries = _trace_entries(result)
            _assert_no_tool_call_after_halt(self, entries)

            # The halted run must not have produced a brief.
            self.assertFalse((workdir / "outputs" / result["run_id"]).exists())

    def test_stop_file_before_run_halts_immediately(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            (workdir / "STOP").write_text("halt\n", encoding="utf-8")
            result = run_research(DEFAULT_QUESTION, workdir, mock=True)
            self.assertEqual(result["status"], "stopped")
            entries = _trace_entries(result)
            tool_calls = [e for e in entries if e["event"] == "tool_call"]
            self.assertEqual(tool_calls, [],
                             "no tool call may run with STOP already present")

    def test_step_budget_halts_mid_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            result = run_research(DEFAULT_QUESTION, workdir, mock=True,
                                  max_steps=2)
            self.assertEqual(result["status"], "stopped")
            self.assertIn("max tool steps", result["reason"])
            entries = _trace_entries(result)
            tool_calls = [e for e in entries if e["event"] == "tool_call"]
            self.assertEqual(len(tool_calls), 2,
                             "exactly max_steps tool calls may run")
            _assert_no_tool_call_after_halt(self, entries)

    def test_token_budget_halts_mid_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            # 10 estimated tokens: the first search result already costs
            # more, so the second tool call must halt.
            result = run_research(DEFAULT_QUESTION, workdir, mock=True,
                                  max_tokens=10)
            self.assertEqual(result["status"], "stopped")
            self.assertIn("tokens", result["reason"])
            self.assertGreater(result["tokens_used"], 10)
            entries = _trace_entries(result)
            _assert_no_tool_call_after_halt(self, entries)

    def test_time_budget_halts_immediately(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            result = run_research(DEFAULT_QUESTION, workdir, mock=True,
                                  max_seconds=0)
            self.assertEqual(result["status"], "stopped")
            self.assertIn("max run time", result["reason"])
            entries = _trace_entries(result)
            tool_calls = [e for e in entries if e["event"] == "tool_call"]
            self.assertEqual(tool_calls, [],
                             "no tool call may run with a 0s budget")

    def test_stop_command_creates_stop_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            from saksi.__main__ import main as cli_main
            rc = cli_main(["--create-stop", "--workdir", str(workdir)])
            self.assertEqual(rc, 0)
            self.assertTrue((workdir / "STOP").exists())
            # The console entry point (saksi-stop) does the same thing.
            (workdir / "STOP").unlink()
            path = killswitch.create_stop_file(workdir)
            self.assertTrue(path.exists())

    def test_watch_halts_on_stop_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            (workdir / "STOP").write_text("halt\n", encoding="utf-8")
            summaries = watch_mode.run_watch(
                workdir, mock=True,
                calendar_path=ROOT / "calendar.mock.json")
            self.assertEqual(len(summaries), 1)
            self.assertEqual(summaries[0]["status"], "stopped")
            self.assertIn("STOP", summaries[0]["halt_reason"])
            # No entry was checked: all three mock entries were skipped.
            self.assertEqual(summaries[0]["counts"]["skipped"], 3)

    def test_watch_step_budget_halts_mid_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            summaries = watch_mode.run_watch(
                workdir, mock=True,
                calendar_path=ROOT / "calendar.mock.json",
                max_steps=1)
            self.assertEqual(len(summaries), 1)
            self.assertEqual(summaries[0]["status"], "stopped")
            self.assertIn("tool calls", summaries[0]["halt_reason"])
            self.assertEqual(summaries[0]["tool_calls"], 1)
            self.assertGreater(summaries[0]["counts"]["skipped"], 0)


if __name__ == "__main__":
    unittest.main()
