"""Kill-switch test: drop STOP mid-run and prove no tool call happens after.

The loop's ``step_hook`` drops the STOP file right after the ``search``
stage finishes. The test then asserts:

1. the run ends with status ``stopped`` (not ``completed``),
2. the trace contains a ``halted`` entry with a reason and timestamp,
3. no ``tool_call`` entry in the trace has a timestamp after the halt,
4. no brief was written for the halted run.
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from saksi.loop import DEFAULT_QUESTION, run_research  # noqa: E402


def _parse_ts(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")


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

            trace_path = Path(result["trace"])
            entries = [json.loads(line) for line in
                       trace_path.read_text(encoding="utf-8").splitlines()
                       if line.strip()]
            halted = [e for e in entries if e["event"] == "halted"]
            self.assertEqual(len(halted), 1, "exactly one halted entry expected")
            halt_ts = _parse_ts(halted[0]["ts"])
            self.assertTrue(halted[0].get("reason"), "halted entry needs a reason")

            tool_calls_after_halt = [
                e for e in entries
                if e["event"] == "tool_call" and _parse_ts(e["ts"]) > halt_ts
            ]
            self.assertEqual(tool_calls_after_halt, [],
                             "tool calls happened after the halt")

            # The halted run must not have produced a brief.
            self.assertFalse((workdir / "outputs" / result["run_id"]).exists())

    def test_stop_file_before_run_halts_immediately(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            (workdir / "STOP").write_text("halt\n", encoding="utf-8")
            result = run_research(DEFAULT_QUESTION, workdir, mock=True)
            self.assertEqual(result["status"], "stopped")
            entries = [json.loads(line) for line in
                       Path(result["trace"]).read_text(encoding="utf-8").splitlines()
                       if line.strip()]
            tool_calls = [e for e in entries if e["event"] == "tool_call"]
            self.assertEqual(tool_calls, [],
                             "no tool call may run with STOP already present")


if __name__ == "__main__":
    unittest.main()
