import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from v2_pipeline.eval.formal_generation import (
    FormalGenerationBlocked,
    _build_prompt,
    _check_question,
    _formal_bridge_violations,
    generate_formal_questions,
)


class FormalQuestionBridgeTests(unittest.TestCase):
    def setUp(self):
        self.chain = {
            "chain_id": "test-chain",
            "category": "implicit_multihop",
            "required_ids": ["eligibility", "procedure"],
            "roles": {"eligibility": "定级", "procedure": "审批"},
            "provenance": {"bridge_term": "Ⅰ级风险作业"},
        }
        clauses = {
            "eligibility": {
                "article_id": "eligibility",
                "text": "既有线路行车时，封锁区段施工作业应按Ⅰ级风险作业管理。",
            },
            "procedure": {
                "article_id": "procedure",
                "text": "Ⅰ级风险作业须报监护岗位审批。",
            },
        }
        self.bundle = SimpleNamespace(
            clause=clauses.__getitem__,
            bm25=SimpleNamespace(ranking=lambda *args, **kwargs: [{"article_id": "eligibility"}]),
        )

    def test_detects_term_across_unicode_width_and_whitespace(self):
        self.assertEqual(
            _formal_bridge_violations("做 I级 风险作业该找谁审批？", "Ⅰ级风险作业"),
            [{"code": "chain_bridge_term", "match": "Ⅰ级风险作业"}],
        )

    def test_generation_check_rejects_bridge_term_and_two_questions(self):
        checked = _check_question(
            "这个封锁区段算哪一类？Ⅰ级风险作业找谁审批？",
            self.chain, self.bundle, [], "封锁区段", "审批",
        )
        self.assertFalse(checked["accepted"])
        self.assertIn("bridge_word_violation", checked["reject_reasons"])
        self.assertIn("multiple_question_sentences", checked["reject_reasons"])

    def test_generation_check_allows_one_question_without_chain_term(self):
        checked = _check_question(
            "行车期间在封锁区段里施工要找谁审批？",
            self.chain, self.bundle, [], "封锁区段", "审批",
        )
        self.assertTrue(checked["accepted"], checked["reject_reasons"])

    def test_parallel_questions_still_fail_with_a_single_question_mark(self):
        for question in (
            "铁路工程的设计活动具体指什么，设计和勘察按什么先后顺序开展？",
            "铁路建设工程竣工验收分几个阶段，以及第一阶段具体检查确认什么？",
        ):
            with self.subTest(question=question):
                checked = _check_question(question, self.chain, self.bundle, [], "范围", "审批")
                self.assertIn("parallel_question_clauses", checked["reject_reasons"])

    def test_generator_receives_bridge_term_as_exclusion(self):
        prompt = _build_prompt(self.chain, self.bundle)
        self.assertIn("禁止在题面出现的桥接术语：Ⅰ级风险作业", prompt)
        self.assertIn("只问一个现场问题", prompt)

    @patch("v2_pipeline.eval.formal_generation.require_target_model")
    @patch("v2_pipeline.eval.formal_generation.OllamaClient")
    def test_too_few_chains_blocks_before_model_inference(self, client, _require_model):
        with self.assertRaises(FormalGenerationBlocked) as raised:
            generate_formal_questions(Path("unused"), self.bundle, {"chains": []}, "local-model")
        self.assertEqual(raised.exception.detail["code"], "FORMAL_CHAIN_COUNT_INSUFFICIENT")
        self.assertEqual(raised.exception.detail["missing"]["implicit_multihop"]["actual"], 0)
        client.assert_not_called()

    @patch("v2_pipeline.eval.formal_generation.MIN_COUNTS", {"implicit_multihop": 1})
    @patch("v2_pipeline.eval.formal_generation.load_isolation_questions", return_value={"questions": []})
    @patch("v2_pipeline.eval.formal_generation.build_formal_model_identity", return_value={})
    @patch("v2_pipeline.eval.formal_generation.require_target_model")
    @patch("v2_pipeline.eval.formal_generation.OllamaClient")
    def test_negative_necessity_with_missing_quote_does_not_pass(
        self, client, _require_model, _identity, _isolation,
    ):
        generation = SimpleNamespace(
            parsed={
                "question": "行车期间在封锁区段里施工要找谁审批？",
                "aspect_a": "封锁区段",
                "aspect_b": "审批",
            },
            error="",
        )
        necessity = SimpleNamespace(parsed={"necessary": False, "evidence_quote": ""}, error="")
        client.side_effect = [
            Mock(generate=Mock(return_value=generation)),
            Mock(generate=Mock(return_value=necessity)),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FormalGenerationBlocked) as raised:
                generate_formal_questions(tmp, self.bundle, {"chains": [self.chain]}, "local-model")
            self.assertFalse((Path(tmp) / "formal_questions.jsonl").exists())
        self.assertEqual(raised.exception.detail["rejections"][0]["reason"],
                         "model_b_invalid_negative_evidence")


if __name__ == "__main__":
    unittest.main()
