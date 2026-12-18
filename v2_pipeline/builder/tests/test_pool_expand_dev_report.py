import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from v2_pipeline.builder.slot_experiments.build_pool_expand_dev_report import DEFAULT_SOURCE, main, short_quote

DEFAULT_REPORT = (Path(__file__).resolve().parents[1] / "slot_experiments" / "reports" /
                  "dev_pool_expand_high_confidence_20261129.json")


class PoolExpandDevReportTest(unittest.TestCase):
    def test_short_quote_stops_at_first_sentence(self):
        self.assertEqual(short_quote("第二十五条　第一条规则。第二条规则。"),
                         "第二十五条　第一条规则。")

    @unittest.skipUnless(DEFAULT_SOURCE.is_file(), "local experiment report not supplied")
    def test_report_regenerates_with_one_cross_doc_high_confidence_pair(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "dev_report.json"
            self.assertEqual(main(["--out", str(output)]), 0)
            with open(output, "r", encoding="utf-8") as handle:
                report = json.load(handle)
        self.assertEqual(report["round_numbers"]["new_articles"], 357)
        self.assertEqual(report["expanded_pool_numbers"]["expanded_articles"], 593)
        self.assertEqual(report["round_numbers"]["new_low_df_pairs"], 4)
        self.assertEqual(len(report["new_high_confidence_candidates"]), 1)
        self.assertEqual(len(report["new_low_df_rejected"]), 3)
        candidate = report["new_high_confidence_candidates"][0]
        self.assertEqual(candidate["source_article_id"], "rail_13_art025")
        self.assertEqual(candidate["target_article_id"], "rail_08_art084")
        self.assertEqual(candidate["source_term"], "高速铁路和地质构造复杂的铁路建设工程")
        self.assertEqual(candidate["df_count"], 3)
        self.assertFalse(candidate["direct_reference"])
        self.assertFalse(candidate["reference_any_direction"])
        self.assertFalse(report["question_authoring_status"]["proven_qualified_implicit_question"])

    @unittest.skipUnless(DEFAULT_REPORT.is_file(), "local experiment report not supplied")
    def test_committed_report_matches_counts(self):
        with open(DEFAULT_REPORT, "r", encoding="utf-8") as handle:
            report = json.load(handle)
        source_path = Path(report["source_report"])
        source_sha = hashlib.sha256(source_path.read_bytes()).hexdigest()
        self.assertEqual(report["status"], "dev_report_ready")
        self.assertEqual(report["source_report_sha256"], source_sha)


if __name__ == "__main__":
    unittest.main()