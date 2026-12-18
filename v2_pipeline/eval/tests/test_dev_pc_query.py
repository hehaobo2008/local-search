"""Pure synthetic tests for the local query entry wrapper."""

from __future__ import annotations

import io
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import v2_pipeline.eval.dev_pc_query as query


def _clause(article_id: str, article_no: str, page: int):
    return {
        "article_id": article_id,
        "article_no": article_no,
        "pdf_page_start": page,
        "doc_id": "manual",
        "version_id": "v1",
        "chapter": "manual:ch1",
        "text": "合成原文",
    }


class FakeRetriever:
    def __init__(self):
        self.clauses = {
            "definition": _clause("definition", "第七条", 3),
            "rule": _clause("rule", "第十一条", 4),
        }
        self.bundle = SimpleNamespace(clause=self.clauses.__getitem__)

    def ranking_rrf(self, question: str, top_k: int = 10):
        return [
            {"article_id": "definition", "rank": 1},
            {"article_id": "rule", "rank": 2},
        ][:top_k]


COMPLETE = {
    "status": "COMPLETE",
    "reason": "",
    "bridge": "A1",
    "bridge_query": "A1 年龄 操作资格 上限",
    "premise": {"article_id": "definition", "quote": "definition quote"},
    "rule": {"article_id": "rule", "quote": "rule quote"},
    "answer": "20周岁至51周岁",
    "outside_first_hop": True,
    "age_min": 20,
    "age_max": 51,
    "exception_applied": True,
}

PARTIAL = {
    "status": "PARTIAL",
    "reason": "scope_missing",
    "premise": None,
    "rule": None,
}


class QueryWrapperTest(unittest.TestCase):
    def setUp(self):
        self.retriever = FakeRetriever()

    def test_complete_has_evidence_and_timings(self):
        with patch.object(query, "predict_stage_chain", return_value={"status": "UNHANDLED", "reason": "x"}), \
             patch.object(query, "predict_definition_bridge", return_value={"status": "UNHANDLED", "reason": "x"}), \
             patch.object(query, "predict_qualification_age", return_value=COMPLETE):
            result = query._query_once("测试问题？", self.retriever, [{}])
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["answer"], "20周岁至51周岁")
        self.assertEqual(len(result["evidence"]), 2)
        self.assertEqual(result["evidence"][1]["article_no"], "第十一条")
        self.assertEqual(result["evidence"][1]["page"], 4)
        self.assertEqual(set(result["timings_ms"]), {"first_hop", "stage", "definition", "qualification", "total"})
        self.assertNotIn("candidates", result)

    def test_partial_returns_candidates_not_answer(self):
        with patch.object(query, "predict_stage_chain", return_value=PARTIAL):
            result = query._query_once("测试问题？", self.retriever, None)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["answer"], "")
        self.assertTrue(result["candidates"])
        self.assertTrue(all(item["candidate"] for item in result["candidates"]))
        self.assertEqual(result["evidence"], [])

    def test_request_error_is_reported(self):
        self.retriever.ranking_rrf = lambda question, top_k=10: (_ for _ in ()).throw(RuntimeError("boom"))
        result = query._process_question("测试问题？", self.retriever, None)
        self.assertEqual(result["status"], "ERROR")
        self.assertEqual(result["reason"], "request_failed")
        self.assertIn("boom", result["error"])

    def test_text_render_has_conclusion_and_evidence(self):
        with patch.object(query, "predict_stage_chain", return_value={"status": "UNHANDLED", "reason": "x"}), \
             patch.object(query, "predict_definition_bridge", return_value={"status": "UNHANDLED", "reason": "x"}), \
             patch.object(query, "predict_qualification_age", return_value=COMPLETE):
            result = query._query_once("测试问题？", self.retriever, [{}])
        text = query._render_text(result)
        self.assertIn("问题　测试问题？", text)
        self.assertIn("已找到完整依据", text)
        self.assertIn("20周岁至51周岁", text)
        self.assertIn("第十一条", text)
        self.assertNotIn("第第十一条条", text)
        self.assertIn("第 4 页", text)
        self.assertIn("用时", text)

    def test_stdin_returns_each_answer_before_waiting_for_next_line(self):
        output = io.StringIO()

        def questions():
            yield "第一问\n"
            self.assertIn("第一问", output.getvalue())
            yield "第二问\n"

        with patch.object(query, "load_db_bundle"), patch.object(query, "DbRetriever", return_value=self.retriever), \
             patch.object(query.sys, "stdin", questions()), patch.object(query.sys, "stdout", output):
            self.assertEqual(query.main(["--builder-artifacts", "fixture"]), 0)
        self.assertIn("第二问", output.getvalue())


if __name__ == "__main__":
    unittest.main()
