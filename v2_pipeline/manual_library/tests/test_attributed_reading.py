import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from v2_pipeline.manual_library.answers import _combine_passages, _recover_case
from v2_pipeline.manual_library.attributed_reading import attributed_case


class AttributedTests(unittest.TestCase):
    packet = [{"id": "S1", "location": "第1行", "text": "灰签交资料室。"},
              {"id": "S2", "location": "第2行", "text": "交接后取回回执。"}]
    parts = [{"id": "P1", "text": "交给谁"}, {"id": "P2", "text": "接着做什么"}]

    def result(self, claims, targets, *, gap="", line2="交接后取回回执。", key2="S2.1", second="answers_request"):
        client = Mock()
        responses = [{"lines": [{"text": "灰签交资料室。", "keys": ["S1.1"]}, {"text": line2, "keys": [key2]}]},
                     {"claims": dict(zip(("L1", "L2"), claims)), "requests": dict(zip(("P1", "P2"), targets)), "gap": gap},
                     {"P1": {"state": "answers_request", "lines": ["L1"]}, "P2": {"state": second, "lines": ["L2"]}}]
        client.generate.side_effect = [SimpleNamespace(parsed=r, error=None, invalid_reason=None, meta={}) for r in responses]
        return attributed_case(client, "灰签交给谁，接着做什么？", self.parts, self.packet)

    def test_two_separate_source_spans_with_a_closed_request(self):
        c = self.result(["supported"] * 2, ["required_steps_complete"] * 2)
        self.assertTrue(c["complete"])
        self.assertEqual([s["source_keys"] for s in c["steps"]], [["S1.1"], ["S2.1"]])

    def test_gap_remains_visible_and_rejected_claim_is_not_published(self):
        c = self.result(["supported", "reject"], ["required_steps_complete", "omitted"], gap="还缺交接后如何回执。")
        self.assertFalse(c["complete"])
        self.assertEqual([s["text"] for s in c["verified_steps"]], ["灰签交资料室。"])
        self.assertEqual(c["missing"], "还缺交接后如何回执。")

    def test_check_published_rows_even_if_first_audit_claims_the_answer_is_complete(self):
        c = self.result(["supported"] * 2, ["required_steps_complete"] * 2, second="different_request")
        self.assertFalse(c["complete"])
        self.assertIn("接着做什么", c["missing"])
        self.assertFalse(c["steps"])

    def test_false_number_unauthorized_id_and_topical_distractor(self):
        c = self.result(["supported"] * 2, ["required_steps_complete"] * 2, line2="要交37份。")
        self.assertFalse(c["complete"])
        self.assertEqual(len(c["citations"]), 1)
        self.assertIsNone(self.result(["supported"] * 2, ["required_steps_complete"] * 2, key2="S9.1"))
        self.assertIsNone(self.result(["supported"] * 2, ["unrelated"] * 2))

    def test_indivisible_completions_never_borrow_a_slot_from_another_version(self):
        def row(n, size=2, doc="d"):
            return {"article_id": f"{doc}:p{n}", "doc_key": doc, "version_id": "v", "snapshot_id": "x",
                    "text": "甲" * size}
        initial = [row(1), row(2)]
        unit = [row(4), row(5)]
        self.assertEqual([r["article_id"] for r in _combine_passages(initial, [], [], [unit])],
                         ["d:p1", "d:p2", "d:p4", "d:p5"])
        self.assertEqual(_combine_passages(initial, [], [], [[row(4, 8640), row(5)]]), initial)
        self.assertEqual(_combine_passages(initial, [], [], [[row(4), row(2, doc="other")]]), initial)

    def test_independent_positive_does_not_cancel_a_detected_conflict(self):
        earlier = [{"complete": False, "unresolved_conflict": True, "verified_steps": []}]
        with patch("v2_pipeline.manual_library.answers.conditional_case", return_value=None), patch(
                "v2_pipeline.manual_library.answers.attributed_case", return_value={"complete": True}):
            self.assertEqual(_recover_case(Mock(), "问", [], [], earlier, {"requirements": []}, []), earlier)

    def test_fallback_cannot_overrule_missing_evidence_or_an_interrupted_review(self):
        complete = {"complete": True, "steps": [{"text": "草稿"}], "verified_steps": [{"text": "草稿"}]}
        earlier = [{"complete": False, "missing": "缺少收尾依据", "verified_steps": []}]
        prepared = {"requirements": [{"state": "missing_rule"}]}
        with patch("v2_pipeline.manual_library.answers.conditional_case", return_value=None), patch(
                "v2_pipeline.manual_library.answers.attributed_case", return_value=complete):
            self.assertEqual(_recover_case(Mock(), "问", [], [], earlier, prepared, []), earlier)
            result, = _recover_case(Mock(), "问", [], [], [], {"verification_incomplete": True}, [])
            self.assertFalse(result["complete"])
            self.assertFalse(result["verified_steps"])

    def test_local_lookup_error_keeps_independently_checked_lines_in_a_partial_group(self):
        direct = self.result(["supported"] * 2, ["required_steps_complete"] * 2)
        earlier = [{"complete": False, "verified_steps": direct["steps"][:1]}]
        prepared = {"verification_incomplete": True, "unverified_parts": ["P2"], "missing": "收尾原句核对失败",
                    "requirements": [{"state": "grounded"}]}
        with patch("v2_pipeline.manual_library.answers.conditional_case", return_value=None), patch(
                "v2_pipeline.manual_library.answers.attributed_case", return_value=direct):
            result, = _recover_case(Mock(), "问", self.parts, self.packet, earlier, prepared, [])
            self.assertFalse(result["complete"])
            self.assertEqual(result["verified_steps"], direct["steps"])
            self.assertEqual(result["citations"], direct["citations"])
            self.assertEqual(result["missing"], prepared["missing"])
            self.assertFalse(result["answer"])
            self.assertFalse(result["steps"])
            for rule in ({"state": "missing_rule"}, {"state": "unknown_fact"},
                         {"state": "grounded", "scope_unverified": True}):
                with self.subTest(rule=rule):
                    result = _recover_case(Mock(), "问", self.parts, self.packet, earlier,
                                           {**prepared, "requirements": [rule]}, [])
                    self.assertEqual(result, earlier)
            disputed = [{**earlier[0], "unresolved_conflict": True}]
            self.assertEqual(_recover_case(Mock(), "问", self.parts, self.packet, disputed, prepared, []), disputed)
