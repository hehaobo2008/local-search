import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from v2_pipeline.eval.dev_definition_bridge_probe import predict_definition_bridge


def clause(key, text, version="v1"):
    return {"article_id": key, "doc_id": "manual", "version_id": version, "text": text}


class DefinitionBridgeProbeTests(unittest.TestCase):
    def setUp(self):
        clauses = {
            "definition": clause(
                "definition",
                "本办法所称资料调查，是指到现场记录周边条件的活动。"
                "本办法所称方案编制，是指比对预算和设备条件后编写工程资料的活动。",
            ),
            "wrong_scope": clause("wrong_scope", "特殊项目方案编制在会议审批后开展。"),
            "wrong_version": clause("wrong_version", "方案编制在预算审批后开展。", "v0"),
            "rule": clause("rule", "第七条 方案编制在原始记录确认后开展。"),
        }
        self.retriever = Mock(bundle=SimpleNamespace(clause=clauses.__getitem__))
        self.retriever.ranking_bm25.return_value = [
            {"article_id": key, "rank": rank} for rank, key in enumerate(clauses, 1)
        ]
        self.client = Mock()
        self.call = Mock(parsed={"choice": "X2"}, error="", invalid_reason="")
        self.call.as_log.return_value = {"model": "local-test"}
        self.client.generate.return_value = self.call
        self.hop1 = [{"article_id": "definition"}]
        self.clauses = clauses

    def test_reads_the_delayed_activity_separately_from_the_prerequisite_request(self):
        question = "先比对预算和设备再写工程资料，现场记录到什么状态才能开始？"
        result = predict_definition_bridge(question, self.retriever, self.hop1, self.client)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["answer"], "原始记录确认")
        self.assertEqual(result["rule"]["article_id"], "rule")
        self.assertTrue(result["outside_first_hop"])
        self.assertNotIn("现场记录到什么状态", self.client.generate.call_args.args[0])

    def test_selection_without_an_applicable_rule_stays_partial(self):
        self.call.parsed = {"choice": "X1"}
        result = predict_definition_bridge("准备写工程资料，现场记录到什么状态才能开始？",
                                           self.retriever, self.hop1, self.client)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertNotIn("rule", result)

    def test_compound_question_stays_unhandled(self):
        result = predict_definition_bridge("要收集哪些资料，现场记录到什么状态才能开始？",
                                           self.retriever, self.hop1, self.client)
        self.assertEqual(result["status"], "UNHANDLED")
        self.client.generate.assert_not_called()

    def test_grounded_choice_is_independent_of_definition_order(self):
        self.clauses["rule"]["text"] = "第七条 方案编制在资料调查成果确认后开展。"
        question = "准备比对预算和设备、编写工程资料，现场记录走到哪一步才能开始？"
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                if reverse:
                    text = self.clauses["definition"]["text"]
                    self.clauses["definition"]["text"] = "。".join(reversed(text.rstrip("。").split("。"))) + "。"
                result = predict_definition_bridge(question, self.retriever, self.hop1)
                self.assertEqual(result["status"], "COMPLETE")
                self.assertEqual(result["answer"], "资料调查成果确认")
                self.assertEqual(result["rule"]["article_id"], "rule")

    def test_grounded_choice_rejects_rule_for_unrelated_waiting_object(self):
        self.clauses["rule"]["text"] = "第七条 方案编制在资料调查成果确认后开展。"
        for waiting in ("贷款", "现场配套设备", "现场记录的贷款"):
            with self.subTest(waiting=waiting):
                question = f"准备比对预算和设备、编写工程资料，{waiting}到什么状态才能开始？"
                result = predict_definition_bridge(question, self.retriever, self.hop1)
                self.assertEqual(result["reason"], "waiting_object_unresolved")
                self.assertNotIn("rule", result)

    def test_grounded_choice_rejects_two_distinct_work_descriptions(self):
        question = "准备到现场记录周边条件，比对预算和设备、编写工程资料，原始记录到什么状态才能开始？"
        result = predict_definition_bridge(question, self.retriever, self.hop1)
        self.assertEqual(result["reason"], "definition_unresolved")
        self.retriever.ranking_bm25.assert_not_called()


if __name__ == "__main__":
    unittest.main()
