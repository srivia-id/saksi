"""Brief-schema test: a full mock run must produce a valid brief.

Validates ``brief.json`` against the output schema (question, claims[],
citations[], unverified[], generated_at), checks that every claim has a
matching citation, that at least one derived figure was computed by the
agent itself, and that the trace + Markdown brief exist alongside it.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from saksi import guardrails  # noqa: E402
from saksi.loop import DEFAULT_QUESTION, run_research  # noqa: E402


class BriefSchemaTest(unittest.TestCase):
    def test_mock_run_produces_valid_brief(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            result = run_research(DEFAULT_QUESTION, workdir, mock=True)
            self.assertEqual(result["status"], "completed")

            out_dir = workdir / "outputs" / result["run_id"]
            brief_json = out_dir / "brief.json"
            brief_md = out_dir / "brief.md"
            self.assertTrue(brief_json.exists(), "brief.json missing")
            self.assertTrue(brief_md.exists(), "brief.md missing")

            brief = json.loads(brief_json.read_text(encoding="utf-8"))
            errors = guardrails.validate_brief(brief)
            self.assertEqual(errors, [], f"brief schema errors: {errors}")

            self.assertEqual(brief["question"], DEFAULT_QUESTION)
            self.assertGreaterEqual(len(brief["claims"]), 3,
                                    "expected several dated claims")
            self.assertGreaterEqual(len(brief["citations"]), 1)
            self.assertGreaterEqual(len(brief["unverified"]), 1)

            # At least one derived figure computed by the agent itself.
            derived = [c for c in brief["claims"] if c["id"].startswith("derived-")]
            self.assertGreaterEqual(len(derived), 1,
                                    "no derived figure in the brief")
            yoy = [c for c in derived if "8.2%" in c["text"]]
            self.assertEqual(len(yoy), 1,
                             "expected a +8.2% year-on-year rice-price figure")

            # Every claim's source must have a matching citation.
            citation_urls = {c["url"] for c in brief["citations"]}
            for claim in brief["claims"]:
                self.assertIn(claim["source_url"], citation_urls)

            # Trace exists and records the whole run.
            trace_path = Path(result["trace"])
            self.assertTrue(trace_path.exists(), "trace file missing")
            events = [json.loads(line)["event"] for line in
                      trace_path.read_text(encoding="utf-8").splitlines()
                      if line.strip()]
            for expected in ("run_started", "plan", "tool_call", "tool_result",
                             "claim_extracted", "synthesis", "brief_written",
                             "run_completed"):
                self.assertIn(expected, events, f"trace missing {expected}")

            # Markdown brief carries the same question and the derived figure.
            md = brief_md.read_text(encoding="utf-8")
            self.assertIn(DEFAULT_QUESTION, md)
            self.assertIn("8.2%", md)

    def test_brief_schema_rejects_bad_brief(self):
        errors = guardrails.validate_brief({"question": "x"})
        self.assertTrue(errors, "invalid brief must produce errors")
        bad_claim = {"id": "c1", "text": "t", "date": "not-a-date",
                     "source_url": "mock://x", "quote": "q",
                     "confidence": "certain"}
        errors = guardrails.validate_claim(bad_claim)
        self.assertGreaterEqual(len(errors), 2)


if __name__ == "__main__":
    unittest.main()
