import unittest
from unittest.mock import Mock, patch

from v2_pipeline.manual_library.cases import assemble_cases
from v2_pipeline.manual_library.crosscheck import reconcile_requirements


def requirement(idx, sid, quote, need="", when="", state="grounded"):
    return {"id": idx, "need": need or quote, "when": when, "state": state,
            "supports": [{"id": sid, "quote": quote, "key": sid + ".1"}] if sid else []}


class StepEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.packet = [{"id": "S1", "location": "1", "text": "甲用 X1。"},
                       {"id": "S2", "location": "2", "text": "乙用 X2。"}]
        self.prepared = {"requirements": [requirement("R1", "S1", "甲用 X1。", when="甲"),
                                          requirement("R2", "S2", "乙用 X2。", when="乙")],
                         "scope_mode": "compare", "question": "Q"}
        self.client = Mock()
        self.generation = self.stub("generate", {"R1": "使用 X1。", "R2": "使用 X2。"})
        self.stub("reconcile_requirements", side_effect=lambda c, q, p, m: p)
        self.check = self.stub("check_answer", {"status": "complete", "supporting_ids": ["S1", "S2"], "missing": "",
                              "matches": {"R1": {"answer_refs": ["A1"], "source_keys": ["S1.1"]},
                                          "R2": {"answer_refs": ["A2"], "source_keys": ["S2.1"]}}})

    def stub(self, name, value=None, **kwargs):
        ctx = patch("v2_pipeline.manual_library.cases." + name, return_value=value, **kwargs)
        stub = ctx.start()
        self.addCleanup(ctx.stop)
        return stub

    def assemble(self):
        return assemble_cases(self.client, "Q", self.packet, [], intent={}, prepared=self.prepared)

    def test_comparison_keeps_all_branches_in_first_group_and_labels_each_clause(self):
        group, = self.assemble()
        self.assertTrue(group["complete"])
        self.assertEqual(group["referenced_answer"], "（甲）使用 X1。 [S1]\n（乙）使用 X2。 [S2]")
        self.assertEqual([c["id"] for c in group["citations"]], ["S1", "S2"])

    def test_missing_rule_and_unproved_scope_override_optimistic_audit(self):
        self.prepared["requirements"].append(requirement("R3", "", "", "登记时限", state="missing_rule"))
        group, = self.assemble()
        self.assertFalse(group["complete"])
        self.assertIn("登记时限", group["missing"])
        self.assertEqual((group["steps"], group["referenced_answer"]), ([], ""))
        self.prepared["requirements"].pop()
        self.prepared["audit_gap"] = "两个条件互斥"
        self.assertEqual(self.assemble()[0]["missing"], "两个条件互斥")

    def test_no_answer_from_paraphrased_quote_or_unknown_source_id(self):
        self.prepared["requirements"] = [requirement("R1", "S99", "甲用 X1。")]
        self.assertEqual(self.assemble(), [])
        self.prepared["requirements"] = [requirement("R1", "S1", "甲用 X2。")]
        self.assertEqual(self.assemble(), [])

    def test_unfounded_numeric_detail_and_empty_generated_step_fall_back_to_exact_source(self):
        self.generation.return_value = {"R1": "请用 X9。", "R2": ""}
        group, = self.assemble()
        self.assertEqual([l["text"] for l in group["steps"]], ["甲用 X1。", "乙用 X2。"])

    def test_checker_rejects_missing_step_even_when_all_evidence_is_in_packet(self):
        self.check.return_value = {"status": "partial", "missing": "未写明乙用哪一项", "supporting_ids": ["S1"]}
        g, = self.assemble()
        self.assertEqual((g["complete"], g["answer"], g["missing"]), (False, "", "未写明乙用哪一项"))

    def test_source_only_hint_is_not_sufficient_for_related_question(self):
        self.prepared["requirements"] = [requirement("R1", "", "", "费用", state="missing_rule")]
        self.assertEqual(self.assemble(), [])

    def test_rule_absence_keeps_only_the_originals_for_the_other_proved_part(self):
        self.check.return_value = {"status": "partial", "missing": "缺少材料要求", "missing_request_ids": ["P2"],
                                   "supporting_ids": ["S1"],
                                   "matches": {"R1": {"answer_refs": ["A1"], "source_keys": ["S1.1"]}}}
        group, = self.assemble()
        self.assertFalse(group["complete"])
        self.assertEqual([item["id"] for item in group["citations"]], ["S1"])
        self.assertEqual([step["requirement"] for step in group["verified_steps"]], ["R1"])
        self.assertEqual(group["missing_request_ids"], ["P2"])


class AdditionalRequirementTests(unittest.TestCase):
    def test_only_source_grounded_scope_review_can_exclude_a_new_candidate(self):
        packet = [{"id": "S1", "text": "取件时交回编号牌。"}, {"id": "S2", "text": "补领时须登记流水号。"},
                  {"id": "S3", "text": "取件后须签收。"}]
        prepared = {"requested_parts": [{"text": "怎样取件？"}], "requirements": [
            {**requirement("R1", "S1", packet[0]["text"]), "part_id": "P1", "reviewed_quote": True},
        ]}
        additional = {"additional": [
            {"relation": "necessary_step", "condition_quote": "", "action_quote": action, "refs": [key]}
            for key, action in (("S1.1", "交回编号牌"), ("S2.1", "登记流水号"), ("S3.1", "签收"))]}
        scoped = {"E1": {"state": "other_scope", "distinguishing_text": "补领时"},
                  "E2": {"state": "other_scope", "distinguishing_text": "库外限定"}}
        with patch("v2_pipeline.manual_library.crosscheck.generate", side_effect=[additional, scoped]):
            result = reconcile_requirements(None, "怎样取件？", prepared, packet)
        self.assertEqual([r["supports"][0]["key"] for r in result["requirements"]], ["S1.1", "S3.1"])

    def test_indispensable_action_is_attached_to_its_own_original(self):
        packet = [{"id": "S1", "location": "1", "text": "先置于台面。"},
                  {"id": "S2", "location": "2", "text": "最后盖章。"}]
        p = {"requirements": [requirement("R1", "S1", packet[0]["text"])]}
        extra = {"relation": "necessary_step", "condition_quote": "", "action_quote": "盖章", "refs": ["S2.1"]}
        with patch("v2_pipeline.manual_library.crosscheck.generate", return_value={"additional": [extra]}):
            result = reconcile_requirements(None, "Q", p, packet)
        r1, r2 = result["requirements"]
        self.assertEqual(r2["supports"], [{"id": "S2", "key": "S2.1", "quote": "最后盖章。"}])
        self.assertEqual(len(p["requirements"]), 1)
        for change in ({**extra, "relation": "conflict"}, {**extra, "action_quote": "涂色"},
                       {**extra, "condition_quote": "无中生有"}):
            with patch("v2_pipeline.manual_library.crosscheck.generate", return_value={"additional": [change]}):
                result = reconcile_requirements(None, "Q", p, packet)
                self.assertTrue(result["audit_gap"])
                self.assertEqual(bool(result.get("unanchored_omission")), change["action_quote"] == "涂色")
