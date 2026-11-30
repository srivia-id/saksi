"""Stage 5 tests: brief-quality regressions.

Each test reproduces one defect found in the 28 Nov 2026 review of the
live demo brief (``outputs/20261127T223156Z-a2ce64/brief.md``) and pins
the fix, using the brief's own sentences as fixtures:

1. An off-topic FAO dairy sub-index claim (skim milk powder, butter,
   cheese) in a rice brief.
2. A summary that dangles ("Official releases attribute the move to:
   By contrast, ...") because a world-index context sentence was
   treated as an attribution of the Indonesian price move.
3. Near-identical claims repeated across outlets (FFPI September 2026
   136.0 points twice; the Rp15,765 retail price three times).

All offline; no network.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from saksi.tools import extract as extract_tool  # noqa: E402
from saksi.tools import synthesize as synthesize_tool  # noqa: E402

TOPIC = {"rice", "beras", "price", "harga", "food", "pangan", "index"}

DAIRY_SENTENCE = (
    "The index stood 16.9 percent below its year-earlier level, with skim "
    "milk powder (SMP) quotations 45.8 percent higher than in October "
    "2025, butter and cheese prices 31.1 and 29.3 percent lower, "
    "respectively, and whole milk powder (WMP) prices broadly unchanged.")

OVERALL_INDEX_SENTENCE = (
    "World food prices edged lower in October as weaker import demand "
    "contributed to monthly declines in cereal, dairy and meat prices, "
    "but were still nearly 6% higher than a year earlier, the United "
    "Nations' Food and Agriculture Organization said on Friday.")

FAO_RICE_INDEX_SENTENCE = (
    "By contrast, the FAO All Rice Price Index increased by 1.6 percent "
    "in October 2026, as harvest delays in some rice exporting countries "
    "added to the upward price pressure exerted by adverse weather "
    "conditions and rising costs.")


def _claim(claim_id, text, date, url, value, unit):
    return {"id": claim_id, "text": text, "date": date, "source_url": url,
            "quote": text, "confidence": "medium", "value": value,
            "unit": unit}


class OffTopicFilterTest(unittest.TestCase):
    def test_dairy_subindex_sentence_is_dropped(self):
        out = extract_tool.extract_facts(
            DAIRY_SENTENCE, "https://www.fao.org/x", "2026-11-23",
            topic_words=TOPIC)
        self.assertEqual(out["claims"], [],
                         "dairy sub-index detail is not a rice-price claim")

    def test_overall_index_sentence_mentioning_dairy_is_kept(self):
        out = extract_tool.extract_facts(
            OVERALL_INDEX_SENTENCE, "https://example.com/a", "2026-11-26",
            topic_words=TOPIC)
        self.assertEqual(len(out["claims"]), 1)
        self.assertEqual(out["claims"][0]["value"], 6)
        self.assertEqual(out["claims"][0]["unit"], "%")


class NearDuplicateTest(unittest.TestCase):
    def test_ffpi_september_claims_collapse_to_one(self):
        claims = [
            _claim("a-1",
                   "The FAO Food Price Index reached 136.0 points in "
                   "September 2026, up 1.5% from August and 5.8% from a "
                   "year earlier.",
                   "2026-09-01", "https://opsaa.iica.int/en/evidences-2751-",
                   136.0, "index points"),
            _claim("b-1",
                   "World food commodity prices, measured by the FAO Food "
                   "Price Index, averaged 136.0 points in September 2026 "
                   "(2014-2016 = 100), +1.5% from August 2026 and +5.8% "
                   "from a year earlier.",
                   "2026-09-01", "https://meridianwire.org/data/"
                   "world-food-price-tracker",
                   136.0, "index points"),
        ]
        citations = [
            {"id": "cite-1", "url": claims[0]["source_url"],
             "title": "World food prices rise 1.5%", "published_date": ""},
            {"id": "cite-2", "url": claims[1]["source_url"],
             "title": "World food price tracker", "published_date": "2026-10-29"},
        ]
        brief = synthesize_tool.synthesize("q", claims, citations)
        ffpi = [c for c in brief["claims"] if c.get("value") == 136.0]
        self.assertEqual(len(ffpi), 1)
        self.assertEqual(ffpi[0]["source_url"], claims[0]["source_url"])
        # The dropped claim's source leaves the Sources list too.
        self.assertEqual(len(brief["citations"]), 1)

    def test_republished_wire_story_collapses_to_one(self):
        base = ("Average rice prices in Indonesia increased across retail, "
                "wholesale and milling levels in October 2026, with the "
                "retail price reaching Rp15,765 (US$0.95) per kilogram, "
                "Statistics Indonesia (BPS) reported on Monday, November 2.")
        claims = [
            _claim("a-1", "TEMPO.CO, Jakarta - " + base,
                   "2026-10-01", "https://en.tempo.co/read/2122822/x",
                   15765, "IDR/kg"),
            _claim("b-1", base,
                   "2026-10-01", "https://agriinsite.com/indonesias-rice-prices-rise",
                   15765, "IDR/kg"),
            _claim("c-1",
                   "Indonesia's average rice prices increased across "
                   "retail, wholesale and milling levels in October 2026, "
                   "with retail prices reaching Rp15,765/kg, up 4.10% "
                   "year-on-year.",
                   "2026-10-01", "https://idnresearchinstitute.com/english/x",
                   15765, "IDR/kg"),
        ]
        citations = [{"id": f"cite-{i + 1}", "url": c["source_url"],
                      "title": "t", "published_date": ""}
                     for i, c in enumerate(claims)]
        brief = synthesize_tool.synthesize("q", claims, citations)
        retail = [c for c in brief["claims"] if c.get("value") == 15765]
        self.assertEqual(len(retail), 1)

    def test_different_grades_same_figure_stay_separate(self):
        claims = [
            _claim("a-1",
                   "Statistics Indonesia (BPS) recorded the average retail "
                   "price of medium rice at Rp14,680 per kg and premium "
                   "rice at Rp16,527 per kg in the third week of October 2026.",
                   "2026-10-01", "https://example.com/a", 14680, "IDR/kg"),
            _claim("b-1",
                   "One kilogram of premium rice was priced at an average "
                   "of Rp14,680 in the third week of October 2026.",
                   "2026-10-01", "https://example.com/b", 14680, "IDR/kg"),
        ]
        citations = [{"id": f"cite-{i + 1}", "url": c["source_url"],
                      "title": "t", "published_date": ""}
                     for i, c in enumerate(claims)]
        brief = synthesize_tool.synthesize("q", claims, citations)
        medium = [c for c in brief["claims"] if c.get("value") == 14680]
        self.assertEqual(len(medium), 2,
                         "same figure, different statements: both kept")


class CauseSummaryTest(unittest.TestCase):
    def test_index_series_derived_text_has_no_double_index(self):
        claims = [
            _claim("a-1",
                   "The FAO Food Price Index averaged 127.1 points in "
                   "October 2025.",
                   "2025-10-03", "https://example.com/a", 127.1,
                   "index points"),
            _claim("a-2",
                   "The FAO Food Price Index averaged 128.4 points in "
                   "October 2026.",
                   "2026-11-06", "https://example.com/a", 128.4,
                   "index points"),
        ]
        derived = synthesize_tool.compute_derived_claims(claims)
        self.assertEqual(len(derived), 1)
        self.assertIn("fao food price index changed by", derived[0]["text"])
        self.assertNotIn("index index", derived[0]["text"])
    def _price_claim(self):
        return _claim("p-1",
                      "The average retail price of rice in Indonesia was "
                      "Rp 15,765 per kg in October 2026.",
                      "2026-10-01", "https://example.com/a", 15765, "IDR/kg")

    def test_context_sentence_is_not_an_attribution(self):
        claims = [
            self._price_claim(),
            _claim("f-1", FAO_RICE_INDEX_SENTENCE, "2026-10-01",
                   "https://www.fao.org/x", 1.6, "%"),
        ]
        citations = [{"id": f"cite-{i + 1}", "url": c["source_url"],
                      "title": "t", "published_date": ""}
                     for i, c in enumerate(claims)]
        brief = synthesize_tool.synthesize("q", claims, citations)
        self.assertNotIn("attribute the move to", brief["summary"])
        self.assertNotIn("By contrast", brief["summary"])
        self.assertTrue(
            any("No fetched release attributes the move" in item["reason"]
                for item in brief["unverified"]),
            "no cause stated: the brief says so instead of inventing one")

    def test_real_cause_claim_reaches_summary_without_connector(self):
        claims = [
            self._price_claim(),
            _claim("c-1",
                   "However, BPS attributes the rise in the rice price to "
                   "higher distribution costs and reduced supply.",
                   "2026-11-02", "https://example.com/b", 4.1, "%"),
        ]
        citations = [{"id": f"cite-{i + 1}", "url": c["source_url"],
                      "title": "t", "published_date": ""}
                     for i, c in enumerate(claims)]
        brief = synthesize_tool.synthesize("q", claims, citations)
        self.assertIn("Official releases attribute the move to: "
                      "BPS attributes the rise in the rice price to higher "
                      "distribution costs and reduced supply.",
                      brief["summary"])
        self.assertNotIn("However,", brief["summary"])


if __name__ == "__main__":
    unittest.main()
