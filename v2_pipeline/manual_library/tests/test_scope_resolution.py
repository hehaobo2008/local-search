import unittest
from unittest.mock import patch

from v2_pipeline.manual_library.scope_resolution import resolve_scope


DEFINITION = {"id": "S1", "text": "本册所称户外柜，是指固定安装在室外的柜体。"}
RULE = {"id": "S2", "text": "户外柜必须登记位置。"}
CONFLICT = {"id": "S3", "text": "户外柜不得登记位置。"}
INDEPENDENT = {"id": "S4", "text": "编号遗失应向值班员登记。"}
REQUEST = "按本册的要求应登记位置吗？"
QUESTION = "这台柜固定安装在车间内。" + REQUEST
PLAN = {"mode": "scope", "term": "户外柜", "refs": ["S2.1"]}


def decision(state, facts=(), focus=""):
    return {"state": state, "facts": list(facts), "focus": focus, "governing": "S2.1", "refs": []}


def resolve(question, parts, originals, proposal, decisions):
    with patch("v2_pipeline.manual_library.scope_resolution.generate", side_effect=[proposal, decisions]), \
            patch("v2_pipeline.manual_library.scope_resolution.check_outcomes", return_value=[]):
        return resolve_scope(None, question, parts, originals)


class ScopeResolutionTests(unittest.TestCase):
    def test_unrelated_requested_attribute_is_not_treated_as_scope(self):
        question = "这台柜已经完成安装。位置登记表一定要用什么颜色的纸，哪里领？"
        with patch("v2_pipeline.manual_library.scope_resolution.generate") as generate:
            self.assertIsNone(resolve_scope(None, question, [{"id": "P1", "text": question}], [DEFINITION, RULE]))
        generate.assert_not_called()

    def test_definition_supports_local_exclusion_and_preserves_another_answer(self):
        followup = "编号遗失要找谁？"
        parts = [{"id": "P1", "text": QUESTION}, {"id": "P2", "text": followup}]
        result = resolve(QUESTION + followup, parts, [DEFINITION, RULE, INDEPENDENT],
                         {"P1": {**PLAN, "refs": ["S1.1"]}, "P2": {"mode": "quote", "term": "", "refs": ["S4.1"]}},
                         {"P1": decision("outside", ["Q1"]), "P2": decision("quote")})
        self.assertTrue(result["complete"])
        self.assertIn("所引规定不适用", result["steps"][0]["text"])
        self.assertEqual(result["steps"][0]["source_keys"], ["S1.1", "S2.1"])
        self.assertEqual(result["steps"][1]["text"], INDEPENDENT["text"])

    def test_positive_case_also_cites_the_membership_evidence(self):
        question = "这台柜固定安装在室外。" + REQUEST
        result = resolve(question, [{"id": "P1", "text": question}], [DEFINITION, RULE],
                         {"P1": PLAN}, {"P1": decision("applies", ["Q1"])})
        self.assertTrue(result["complete"])
        self.assertIn(RULE["text"], result["steps"][0]["text"])
        self.assertEqual(result["steps"][0]["source_keys"], ["S1.1", "S2.1"])

    def test_unknown_installation_and_missing_definition_have_different_prompts(self):
        question = "这台柜有独立电源。柜体位置尚未核实。" + REQUEST
        parts = [{"id": "P1", "text": question}]
        unknown = resolve(question, parts, [DEFINITION, RULE],
                          {"P1": PLAN}, {"P1": decision("need_fact", focus="F1")})
        self.assertFalse(unknown["complete"])
        self.assertIn("还需确认", unknown["missing"])
        self.assertIn("固定安装在室外", unknown["missing"])
        missing = resolve(question, parts, [RULE], {"P1": PLAN}, {"P1": decision("missing_definition")})
        self.assertFalse(missing["complete"])
        self.assertIn("缺少", missing["missing"])
        self.assertIn("定义", missing["missing"])
        self.assertNotIn("还需确认", missing["missing"])
        unjustified_negative = resolve(question, parts, [RULE], {"P1": PLAN},
                                      {"P1": decision("outside", ["Q1"])})
        self.assertFalse(unjustified_negative["complete"])
        self.assertIn("定义", unjustified_negative["missing"])
        fallback_focus = resolve(question, parts, [DEFINITION, RULE], {"P1": PLAN},
                                  {"P1": decision("need_fact", focus="型号是不是属于室外")})
        self.assertFalse(fallback_focus["complete"])
        self.assertIn("现场条件", fallback_focus["missing"])

    def test_unstated_fact_cannot_support_a_negative_conclusion(self):
        question = "这台柜有独立电源。柜体位置尚未核实。" + REQUEST
        self.assertIsNone(resolve(question, [{"id": "P1", "text": question}], [DEFINITION, RULE],
                                  {"P1": PLAN}, {"P1": decision("outside", ["Q2"])}))

    def test_missing_document_scope_points_to_its_activity_and_keeps_an_independent_rule(self):
        question = "这次只盘点车间设备。仅凭这份文件，得请有证人员吗？编号遗失要找谁？"
        scope = {"id": "S6", "text": "第二条　开展现场封存相关活动及其监督管理，适用本办法。"}
        licensing = {"id": "S2", "text": "封存人员应当取得证书后开展现场封存活动。"}
        parts = [{"id": "P1", "text": question.split("编号")[0]}, {"id": "P2", "text": "编号遗失要找谁？"}]
        result = resolve(question, parts, [scope, licensing, INDEPENDENT],
                         {"P1": {**PLAN, "term": "封存人员"},
                          "P2": {"mode": "quote", "term": "", "refs": ["S4.1"]}},
                         {"P1": decision("applies", ["Q1"])})
        self.assertFalse(result["complete"])
        self.assertIn("「现场封存」", result["missing"])
        self.assertNotIn("封存人员", result["missing"])
        self.assertEqual([c["id"] for c in result["citations"]], ["S6", "S4"])
        self.assertEqual([s["requirement"] for s in result["verified_steps"]], ["P2"])

    def test_opposite_rules_remain_open_even_if_the_reader_claims_applicability(self):
        question = "这台柜固定安装在室外。" + REQUEST
        result = resolve(question, [{"id": "P1", "text": question}], [DEFINITION, RULE, CONFLICT],
                         {"P1": PLAN}, {"P1": decision("applies", ["Q1"])})
        self.assertFalse(result["complete"])
        self.assertFalse(result["verified_steps"])
        self.assertIn("相反要求", result["missing"])
        self.assertEqual([c["id"] for c in result["citations"]], ["S1", "S2", "S3"])
