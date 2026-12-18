"""门禁诊断与开发实验回归测试（不调用模型；只读已生成产物）。"""

import json
import unittest
from pathlib import Path

from v2_pipeline.eval.diagnose_formal_gate import diagnose
from v2_pipeline.eval.dev_hop_experiment import _segment_gap

REPO = Path(__file__).resolve().parents[3]


def _load(path: Path):
    if not path.exists():
        raise unittest.SkipTest("missing artifact: %s" % path)
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


class FormalDiagnosisRegressionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.per = _load(REPO / "v2_pipeline/eval/reports/formal/per_question_results.jsonl")
        cls.calls = _load(REPO / "v2_pipeline/eval/reports/formal/model_calls.jsonl")
        cls.questions = _load(REPO / "v2_pipeline/eval/formal/questions/formal_questions.jsonl")
        cls.report = diagnose(cls.per, cls.calls, cls.questions)

    def test_multihop_coverage_and_decision_cause(self):
        route = self.report["routes"]["group_plus_sag2"]
        self.assertEqual(route["coverage"]["multihop_n"], 3)
        self.assertEqual(route["coverage"]["first_in_top10"], 3)
        self.assertEqual(route["coverage"]["second_in_top10"], 1)
        self.assertEqual(route["coverage"]["outside_required_total"], 2)
        self.assertEqual(route["decision"]["status_counts"].get("COMPLETE"), 12)
        self.assertEqual(route["two_hop"]["triggered"], 0)

    def test_refusal_and_group_counts(self):
        for route in ("group_plus_sag2", "sag2_local_original", "group_same_pool", "single_rrf"):
            row = self.report["routes"][route]
            self.assertEqual(row["refusals"]["broken_complete"], 2, route)
            self.assertEqual(row["refusals"]["no_answer_with_evidence"], 3, route)
            self.assertEqual(row["refusals"]["answerable_no_support"], 0, route)
        self.assertEqual(self.report["routes"]["group_same_pool"]["pollution"]["wrong_chapter"], 5)
        self.assertEqual(self.report["model_call_status_counts"].get("COMPLETE"), 23)
        self.assertEqual(self.report["model_call_status_counts"].get("PARTIAL"), 1)

    def test_models_and_schema_are_clean(self):
        for row in self.per:
            self.assertEqual(row["schema_errors"], [])
        self.assertEqual(self.report["model_call_invalid"], 0)


@unittest.skipUnless((REPO / "v2_pipeline/eval/reports/dev_20261129/dev_results.json").is_file(),
                     "local dev experiment report not supplied")
class DevIsolationRegressionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dev = json.loads(
            (REPO / "v2_pipeline/eval/reports/dev_20261129/dev_results.json").read_text(encoding="utf-8")
        )

    def test_dev_docs_disjoint_and_policy_direction(self):
        manifest = self.dev["manifest"]
        self.assertFalse(set(manifest["dev_docs"]) & set(manifest["frozen_eval_docs"]))
        self.assertLess(manifest["worst_frozen_overlap"]["similarity"], 0.5)
        baseline = self.dev["baseline_model_group_plus"]
        corrected = self.dev["coverage_gated_pool_then_hop"]
        self.assertEqual((baseline["multihop_complete"], baseline["multihop_n"]), (0, 3))
        self.assertEqual((corrected["multihop_complete"], corrected["multihop_n"]), (3, 3))
        self.assertEqual(corrected["hop2_net"], 1)
        self.assertEqual(corrected["multihop_polluted"], 0)

    def test_segment_gap_helper(self):
        items = [{"text": "铁路道口故障处置与安全地点"}]
        gap, segment, ratio = _segment_gap("怎么处置？单位罚多少、个人罚多少？", items)
        self.assertTrue(gap)
        self.assertIn("罚", segment)
        self.assertLess(ratio, 0.8)


if __name__ == "__main__":
    unittest.main()