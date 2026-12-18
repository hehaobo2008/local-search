"""隐性链构建入口的离线单测（不调用模型）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2_pipeline.eval import run_dev_implicit_chain_probe as probe  # noqa: E402


def _clause(article_id, doc_id, text, article_no="第一条"):
    return {
        "article_id": article_id,
        "doc_id": doc_id,
        "doc_title": "测试文档",
        "version_id": doc_id + ":v1",
        "scope_tag": doc_id + ":v1",
        "article_no": article_no,
        "chapter": doc_id + ":ch01",
        "text": text,
    }


class FakeBundle:
    def __init__(self, clauses, links=()):
        self.clauses = list(clauses)
        self.by_id = {clause["article_id"]: clause for clause in clauses}
        self.links = list(links)

    def clause(self, article_id):
        return self.by_id[article_id]


class FakeRetriever:
    def __init__(self, bm25, rrf):
        self._bm25 = bm25
        self._rrf = rrf

    def ranking_bm25(self, question, top_k=10):
        return [{"article_id": item, "rank": index + 1, "score": 0.0}
                for index, item in enumerate(self._bm25[:top_k])]

    def ranking_rrf(self, question, top_k=10):
        return [{"article_id": item, "rank": index + 1, "score": 0.0}
                for index, item in enumerate(self._rrf[:top_k])]


SPEC = {
    "first_id": "A",
    "second_id": "B",
    "leak_terms": ["四个阶段", "组织部门"],
    "clause_scenario_terms": ["四个阶段"],
    "clause_rule_terms": ["组织"],
    "answer_scenario_terms": ["四个阶段"],
    "answer_rule_terms": ["组织"],
}


def _bundle(links=()):
    return FakeBundle(
        [
            _clause("A", "d1", "竣工验收分为四个阶段。"),
            _clause("B", "d1", "正式验收由项目审批部门组织。"),
        ],
        links=links,
    )


class ScreeningTest(unittest.TestCase):
    def test_pass_when_no_reference_no_leak_and_second_outside_top4(self):
        retriever = FakeRetriever(["A", "X", "Y"], ["A", "X", "Y", "Z", "B"])
        result = probe._screen_question(SPEC, "验收分几步，最后谁组织？", _bundle(), retriever)
        self.assertTrue(result["passed"])
        self.assertTrue(result["second_outside_top4"])
        self.assertFalse(result["second_outside_top10"])

    def test_reject_reference_either_direction(self):
        links = [{"from_id": "B", "to_id": "A", "link_type": "reference"}]
        retriever = FakeRetriever(["A", "X", "Y"], ["A", "X", "Y", "Z", "B"])
        result = probe._screen_question(SPEC, "验收分几步，最后谁组织？", _bundle(links), retriever)
        self.assertFalse(result["passed"])
        self.assertTrue(result["reference_either_direction"])

    def test_reject_leak_and_both_top3(self):
        retriever = FakeRetriever(["A", "B", "Y"], ["A", "B", "Y"])
        result = probe._screen_question(SPEC, "四个阶段里最后谁组织？", _bundle(), retriever)
        self.assertFalse(result["passed"])
        self.assertIn("四个阶段", result["leak_terms_hit"])
        self.assertTrue(result["both_in_bm25_top3"])

    def test_reject_when_second_inside_top4(self):
        retriever = FakeRetriever(["A", "X", "Y"], ["A", "X", "B", "Z"])
        result = probe._screen_question(SPEC, "验收分几步，最后谁组织？", _bundle(), retriever)
        self.assertFalse(result["passed"])
        self.assertFalse(result["second_outside_top4"])

    def test_single_sentence_rule(self):
        self.assertTrue(probe._single_sentence("验收分几步，最后谁组织？"))
        self.assertFalse(probe._single_sentence("验收分几步？最后谁组织？"))


class NecessityTest(unittest.TestCase):
    def _results(self, a_answer, b_answer, b_quote, both_answer):
        return {
            "a_only": {"answer": a_answer, "evidence_quotes": ["竣工验收分为四个阶段"]},
            "b_only": {"answer": b_answer, "evidence_quotes": [b_quote]},
            "both": {
                "answer": both_answer,
                "evidence_quotes": ["竣工验收分为四个阶段", "正式验收由项目审批部门组织"],
            },
        }

    def test_accept_when_each_side_misses_the_other_aspect(self):
        results = self._results(
            "验收分为四个阶段。",
            "正式验收由项目审批部门组织。",
            "正式验收由项目审批部门组织",
            "验收分为四个阶段；正式验收由项目审批部门组织。",
        )
        checks = probe._verify_necessity(
            SPEC, "验收分几步，最后谁组织？",
            "竣工验收分为四个阶段。", "正式验收由项目审批部门组织。", results,
        )
        self.assertTrue(checks["accepted"])

    def test_reject_when_a_alone_gives_rule(self):
        results = self._results(
            "验收分为四个阶段，由项目审批部门组织。",
            "正式验收由项目审批部门组织。",
            "正式验收由项目审批部门组织",
            "验收分为四个阶段；正式验收由项目审批部门组织。",
        )
        checks = probe._verify_necessity(
            SPEC, "验收分几步，最后谁组织？",
            "竣工验收分为四个阶段。", "正式验收由项目审批部门组织。", results,
        )
        self.assertFalse(checks["accepted"])
        self.assertTrue(checks["a_only_answer_claims_rule"])

    def test_reject_when_b_alone_can_ground_scenario(self):
        results = self._results(
            "验收分为四个阶段。",
            "验收分为四个阶段，正式验收由项目审批部门组织。",
            "验收分为四个阶段，正式验收由项目审批部门组织",
            "验收分为四个阶段；正式验收由项目审批部门组织。",
        )
        checks = probe._verify_necessity(
            SPEC, "验收分几步，最后谁组织？",
            "竣工验收分为四个阶段。", "正式验收由项目审批部门组织。", results,
        )
        self.assertFalse(checks["accepted"])
        self.assertTrue(checks["b_only_can_answer_fully"])


class NormalizationTest(unittest.TestCase):
    def test_two_question_marks_merge_to_one(self):
        question, normalized = probe._normalize_question("验收分几步？最后谁组织？")
        self.assertTrue(normalized)
        self.assertTrue(probe._single_sentence(question))
        self.assertEqual(question, "验收分几步，最后谁组织？")

    def test_negated_rule_is_not_claimed(self):
        self.assertFalse(probe._claims("原文没有具体说明第一阶段检查确认什么。", ["检查确认"]))
        self.assertTrue(probe._claims("第一阶段检查确认质量情况。", ["检查确认"]))


if __name__ == "__main__":
    unittest.main()