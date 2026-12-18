"""共享分词契约与 BM25/RRF 的确定性测试（冻结口径，标准库 unittest）。"""

import unittest

from v2_pipeline.eval.contract import (
    BM25,
    RRF_K,
    cn_number_to_int,
    rrf_fuse,
    tokenize,
    validate_answer_group,
)


class TokenizerContractTest(unittest.TestCase):
    def test_cn_numeral_contract_examples(self):
        self.assertEqual(cn_number_to_int("十六"), 16)
        self.assertEqual(cn_number_to_int("一六"), 16)
        self.assertEqual(cn_number_to_int("零一六"), 16)
        self.assertEqual(cn_number_to_int("一百零二"), 102)
        self.assertEqual(cn_number_to_int("二百三十五"), 235)

    def test_article_protected_tokens_normalized(self):
        self.assertIn("第16条", tokenize("第十六条"))
        self.assertIn("第16条", tokenize("第一六条"))
        self.assertIn("第16条", tokenize("第０１６条"))
        self.assertIn("第2章", tokenize("第０２章"))

    def test_decimal_levels_are_distinct_and_preserved(self):
        tokens = tokenize("3.5 与 3.5.2 以及 3.05")
        self.assertIn("3.5", tokens)
        self.assertIn("3.5.2", tokens)
        self.assertIn("3.05", tokens)
        self.assertNotIn("3.50", tokens)

    def test_ascii_run_lowercased_and_cjk_bigram(self):
        tokens = tokenize("BGE Small v1.5 试块")
        self.assertIn("bge", tokens)
        self.assertIn("small", tokens)
        self.assertIn("v1", tokens)
        self.assertIn("试块", tokens)
        self.assertIn("试", tokens)
        self.assertIn("块", tokens)

    def test_protected_tokens_are_appended_in_order(self):
        tokens = tokenize("见3.5和第十六条")
        self.assertLess(tokens.index("3.5"), tokens.index("第16条"))


class Bm25Test(unittest.TestCase):
    def test_deterministic_and_positive_idf(self):
        docs = [
            {"article_id": "b:2", "text": "施工单位应当对试块进行现场取样"},
            {"article_id": "a:1", "text": "建设单位应当组织竣工验收并备案"},
            {"article_id": "c:3", "text": "监理单位应当检查隐蔽工程"},
        ]
        first = BM25(docs).ranking("试块取样", top_k=3)
        second = BM25(docs).ranking("试块取样", top_k=3)
        self.assertEqual(first, second)
        scores = BM25(docs).scores(tokenize("试块"))
        self.assertGreater(scores[0], 0.0)
        self.assertTrue(all(score >= 0.0 for score in scores))

    def test_tie_break_by_article_id(self):
        ties = BM25(
            [
                {"article_id": "z:2", "text": "完全无关"},
                {"article_id": "a:1", "text": "完全无关"},
            ]
        ).ranking("无关词")
        self.assertEqual([row["article_id"] for row in ties], ["a:1", "z:2"])

    def test_rrf_tie_break_by_article_id(self):
        fused = rrf_fuse([["b:1", "a:1"], ["a:1", "b:1"]], k=RRF_K, pool=50)
        self.assertEqual([row["article_id"] for row in fused], ["a:1", "b:1"])


def _item(article_id, source_id):
    return {
        "source_id": source_id,
        "role_tag": "证据",
        "article_id": article_id,
        "doc_id": "rail_quality",
        "doc_title": "铁路建设工程质量监督管理规定",
        "version_id": "amended_2021_12_23",
        "article_no": "第八条",
        "snippet": "摘录",
        "full_text": "全文",
    }


def _group(items, completeness="COMPLETE", note=None):
    group = {
        "group_id": "G1",
        "scenario_label": "证据组",
        "completeness": completeness,
        "items": items,
        "summary": {
            "status": "done",
            "text": "依据 [S1] 的条款。",
            "cited_ids": [items[0]["source_id"]],
        },
    }
    if note is not None:
        group["missing_note"] = note
    return group


class AnswerGroupSchemaTest(unittest.TestCase):
    def test_accepts_single(self):
        single = {
            "mode": "single",
            "query": "q",
            "groups": [_group([_item("rail_quality:art-8", "S1")])],
            "timings_ms": {},
        }
        self.assertEqual(validate_answer_group(single), [])

    def test_rejects_single_with_two_items(self):
        card = {
            "mode": "single",
            "query": "q",
            "groups": [_group([_item("a", "S1"), _item("b", "S2")])],
            "timings_ms": {},
        }
        self.assertIn("groups[0]:single_items_more_than_one", validate_answer_group(card))

    def test_partial_requires_note(self):
        card = {
            "mode": "group",
            "query": "q",
            "groups": [_group([_item("a", "S1")], "PARTIAL")],
            "timings_ms": {},
        }
        self.assertIn("groups[0]:partial_requires_missing_note", validate_answer_group(card))

    def test_no_support_requires_empty_groups(self):
        card = {
            "mode": "no_support",
            "query": "q",
            "groups": [_group([_item("a", "S1")])],
            "timings_ms": {},
        }
        self.assertIn("no_support_requires_empty_groups", validate_answer_group(card))


if __name__ == "__main__":
    unittest.main()