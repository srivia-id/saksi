"""Tests for the Stage 2 watch mode (saksi/watch.py).

Covers calendar validation, content fingerprinting, the full cycle
outcome ladder (baseline -> unchanged -> changed -> released),
the search fallback (released_via_search / check_failed), and the
STOP-file halt. Live network is never touched: mock calendar pages
and a monkeypatched fetch are used throughout.
"""

import json
import tempfile
import unittest
from pathlib import Path

from saksi import killswitch, watch as watch_mode
from saksi.tools import fetch as fetch_tool


def _entry(entry_id, check_url, expected_date=None, keywords=None,
           search_query=None, kind="data_release"):
    return {
        "id": entry_id,
        "topic": f"Test entry {entry_id}",
        "kind": kind,
        "source": "TEST",
        "url": check_url,
        "check_url": check_url,
        "expected_date": expected_date,
        "timezone": "Asia/Jakarta",
        "keywords": keywords or [],
        "search_query": search_query,
        "notes": "",
    }


class TestCalendarValidation(unittest.TestCase):
    def test_valid_calendar_loads(self):
        root = Path(__file__).resolve().parent.parent
        entries = watch_mode.load_calendar(root / "calendar.json")
        self.assertGreaterEqual(len(entries), 5)
        ids = [e["id"] for e in entries]
        self.assertEqual(len(ids), len(set(ids)))

    def test_mock_calendar_loads(self):
        root = Path(__file__).resolve().parent.parent
        entries = watch_mode.load_calendar(root / "calendar.mock.json")
        self.assertEqual(len(entries), 3)

    def test_bad_kind_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cal.json"
            path.write_text(json.dumps({"version": 1, "entries": [
                _entry("x", "https://example.com/", kind="teleport")]}))
            with self.assertRaises(watch_mode.WatchError):
                watch_mode.load_calendar(path)

    def test_bad_date_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cal.json"
            path.write_text(json.dumps({"version": 1, "entries": [
                _entry("x", "https://example.com/",
                       expected_date="1 Dec 2026")]}))
            with self.assertRaises(watch_mode.WatchError):
                watch_mode.load_calendar(path)

    def test_duplicate_id_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cal.json"
            path.write_text(json.dumps({"version": 1, "entries": [
                _entry("x", "https://example.com/"),
                _entry("x", "https://example.com/")]}))
            with self.assertRaises(watch_mode.WatchError):
                watch_mode.load_calendar(path)

    def test_missing_file_rejected(self):
        with self.assertRaises(watch_mode.WatchError):
            watch_mode.load_calendar("/nonexistent/calendar.json")


class TestFingerprint(unittest.TestCase):
    def test_hash_ignores_whitespace(self):
        self.assertEqual(
            watch_mode.content_hash("Inflasi  November\n2026"),
            watch_mode.content_hash("Inflasi November 2026"))

    def test_hash_changes_with_content(self):
        self.assertNotEqual(
            watch_mode.content_hash("Inflasi November 2026"),
            watch_mode.content_hash("Inflasi Desember 2026"))

    def test_keywords_present_case_insensitive(self):
        present = watch_mode.keywords_present(
            "PENGUMUMAN Hasil Seleksi Substansi 30 November 2026",
            ["Pengumuman Hasil Seleksi Substansi", "30 November 2026",
             "Tidak Ada"])
        self.assertEqual(present, ["Pengumuman Hasil Seleksi Substansi",
                                   "30 November 2026"])


class TestWatchCycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workdir = Path(self.tmp.name)
        self._orig_fetch = fetch_tool.fetch

    def tearDown(self):
        fetch_tool.fetch = self._orig_fetch
        self.tmp.cleanup()

    def _stub_fetch(self, pages):
        """pages: url -> text (str) or Exception to raise."""
        def fake_fetch(url, *, mock=True):
            value = pages[url]
            if isinstance(value, Exception):
                raise value
            return {"url": url, "title": url, "text": value,
                    "published_date": "", "fetched_at": "2026-11-28T10:00:00Z",
                    "bytes": len(value.encode("utf-8")), "provider": "stub"}
        fetch_tool.fetch = fake_fetch

    def test_baseline_then_unchanged_then_changed(self):
        url = "mock://test-page"
        entries = [_entry("e1", url, keywords=["Inflasi", "November 2026"])]
        self._stub_fetch({url: "Inflasi November 2026 dijadwalkan 1 Desember."})
        cycle = watch_mode.WatchCycle(self.workdir, entries, mock=True)
        summary = cycle.run()
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["counts"]["baseline"], 1)

        cycle = watch_mode.WatchCycle(self.workdir, entries, mock=True)
        summary = cycle.run()
        self.assertEqual(summary["counts"]["unchanged"], 1)

        self._stub_fetch({url: "Inflasi November 2026 TERBIT 1 Desember 2026."})
        cycle = watch_mode.WatchCycle(self.workdir, entries, mock=True)
        summary = cycle.run()
        self.assertEqual(summary["counts"]["changed"], 1)
        self.assertEqual(summary["changes"][0]["entry_id"], "e1")

    def test_released_when_date_arrived_and_keywords_present(self):
        url = "mock://test-release"
        entries = [_entry("e1", url, expected_date="2026-11-20",
                          keywords=["Musim Hujan 2026/2027"])]
        self._stub_fetch({url: "Prediksi Musim Hujan 2026/2027 telah terbit."})
        cycle = watch_mode.WatchCycle(self.workdir, entries, mock=True)
        summary = cycle.run()
        self.assertEqual(summary["counts"]["released"], 1)

    def test_not_released_before_expected_date(self):
        url = "mock://test-future"
        entries = [_entry("e1", url, expected_date="2026-12-01",
                          keywords=["Inflasi"])]
        self._stub_fetch({url: "Inflasi November 2026 dijadwalkan 1 Desember."})
        cycle = watch_mode.WatchCycle(self.workdir, entries, mock=True)
        summary = cycle.run()
        self.assertEqual(summary["counts"]["baseline"], 1)
        self.assertEqual(summary["counts"]["released"], 0)

    def test_check_failed_when_fetch_fails_and_no_fallback(self):
        url = "mock://test-broken"
        entries = [_entry("e1", url)]
        self._stub_fetch({url: fetch_tool.FetchError("boom")})
        cycle = watch_mode.WatchCycle(self.workdir, entries, mock=True)
        summary = cycle.run()
        self.assertEqual(summary["counts"]["check_failed"], 1)
        # State is NOT poisoned by a failed check.
        state = json.loads((self.workdir / "watch_state.json").read_text())
        self.assertNotIn("e1", state["entries"])

    def test_released_via_search_when_fetch_fails(self):
        # Fetch fails; the mock search catalogue has a BMKG sample whose
        # title + snippet contain both keywords.
        url = "mock://test-missing"
        entries = [_entry("e1", url, expected_date="2026-09-22",
                          keywords=["BMKG", "2026/2027"],
                          search_query="BMKG 2026/2027 outlook",
                          kind="outlook")]
        self._stub_fetch({url: fetch_tool.FetchError("403 Forbidden")})
        cycle = watch_mode.WatchCycle(self.workdir, entries, mock=True)
        summary = cycle.run()
        self.assertEqual(summary["counts"]["released_via_search"], 1)
        self.assertTrue(summary["changes"][0]["citation_url"]
                        .startswith("mock://watch-bmkg"))

    def test_search_fallback_rejects_non_official_results(self):
        # Keywords that no mock catalogue title/snippet contains together.
        url = "mock://test-missing"
        entries = [_entry("e1", url, expected_date="2026-09-22",
                          keywords=["BMKG", "Zebra Pelangi"],
                          search_query="BMKG 2026/2027 outlook",
                          kind="outlook")]
        self._stub_fetch({url: fetch_tool.FetchError("403 Forbidden")})
        cycle = watch_mode.WatchCycle(self.workdir, entries, mock=True)
        summary = cycle.run()
        self.assertEqual(summary["counts"]["check_failed"], 1)

    def test_stop_file_halts_cycle(self):
        url = "mock://test-page"
        entries = [_entry("e1", url), _entry("e2", url)]
        self._stub_fetch({url: "some text"})
        killswitch.create_stop_file(self.workdir)
        try:
            cycle = watch_mode.WatchCycle(self.workdir, entries, mock=True)
            summary = cycle.run()
        finally:
            killswitch.remove_stop_file(self.workdir)
        self.assertEqual(summary["status"], "stopped")
        self.assertEqual(summary["counts"]["skipped"], 2)

    def test_released_entry_is_silent_on_repeat_cycle(self):
        url = "mock://test-release"
        entries = [_entry("e1", url, expected_date="2026-11-20",
                          keywords=["Musim Hujan 2026/2027"])]
        self._stub_fetch({url: "Prediksi Musim Hujan 2026/2027 telah terbit."})
        first = watch_mode.WatchCycle(self.workdir, entries, mock=True).run()
        self.assertEqual(first["counts"]["released"], 1)
        second = watch_mode.WatchCycle(self.workdir, entries, mock=True).run()
        self.assertEqual(second["counts"]["released"], 0)
        self.assertEqual(second["counts"]["unchanged"], 1)
        self.assertEqual(second["changes"], [])

    def test_page_change_after_release_reports_changed(self):
        url = "mock://test-release"
        entries = [_entry("e1", url, expected_date="2026-11-20",
                          keywords=["Musim Hujan 2026/2027"])]
        self._stub_fetch({url: "Prediksi Musim Hujan 2026/2027 telah terbit."})
        watch_mode.WatchCycle(self.workdir, entries, mock=True).run()
        self._stub_fetch({url: "REVISI: Prediksi Musim Hujan 2026/2027 "
                               "diperbarui Januari 2027."})
        second = watch_mode.WatchCycle(self.workdir, entries, mock=True).run()
        self.assertEqual(second["counts"]["changed"], 1)
        self.assertEqual(second["counts"]["released"], 0)

    def test_check_failed_before_due_date_says_so(self):
        url = "mock://test-broken"
        entries = [_entry("e1", url, expected_date="2026-12-01",
                          keywords=["Inflasi"],
                          search_query="BPS inflasi November 2026")]
        self._stub_fetch({url: fetch_tool.FetchError("403 Forbidden")})
        cycle = watch_mode.WatchCycle(self.workdir, entries, mock=True)
        summary = cycle.run()
        self.assertEqual(summary["counts"]["check_failed"], 1)
        record = summary["failures"][0]
        self.assertIn("not due until 2026-12-01", record["detail"])
        # No search was spent before the due date.
        self.assertEqual(summary["tool_calls"], 1)

    def test_mock_calendar_cycle(self):
        root = Path(__file__).resolve().parent.parent
        # Expected outcomes depend on the current date: an entry counts
        # as released once its expected date has arrived and its keywords
        # are present in the sample page (LPDP: 30 Nov 2026; BPS: 1 Dec
        # 2026). Hardcoding released == 1 went stale on 30 Nov 2026,
        # when the LPDP entry legitimately flipped to released. The
        # date is read in each entry's own timezone, exactly like the
        # watch cycle does — the VM clock is UTC, a day behind WITA
        # in the morning.
        calendar = json.loads((root / "calendar.mock.json").read_text())
        expected_released = 0
        expected_baseline = 0
        for entry in calendar["entries"]:
            text = fetch_tool.fetch(entry["check_url"], mock=True)["text"]
            released = (
                entry["expected_date"]
                <= watch_mode._today_in(entry["timezone"])
                and all(kw.lower() in text.lower()
                        for kw in entry["keywords"]))
            if released:
                expected_released += 1
            else:
                expected_baseline += 1
        summaries = watch_mode.run_watch(
            self.workdir, mock=True,
            calendar_path=root / "calendar.mock.json")
        self.assertEqual(len(summaries), 1)
        summary = summaries[0]
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["counts"]["released"], expected_released)
        self.assertEqual(summary["counts"]["baseline"], expected_baseline)
        # State + log were written.
        self.assertTrue((self.workdir / "watch_state.json").exists())
        log_lines = (self.workdir / "watch_log.jsonl").read_text().splitlines()
        events = [json.loads(line)["event"] for line in log_lines]
        self.assertIn("cycle_started", events)
        self.assertIn("cycle_finished", events)
        self.assertEqual(events.count("entry_checked"), 3)
        # A repeat cycle stays silent about the already-reported release.
        second = watch_mode.run_watch(
            self.workdir, mock=True,
            calendar_path=root / "calendar.mock.json")[0]
        self.assertEqual(second["counts"]["released"], 0)
        self.assertEqual(second["counts"]["unchanged"], 3)
        self.assertEqual(second["changes"], [])


if __name__ == "__main__":
    unittest.main()
