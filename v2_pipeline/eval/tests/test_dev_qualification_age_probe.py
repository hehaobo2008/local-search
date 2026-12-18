"""Pure synthetic tests for the qualification-age DEV probe."""

from __future__ import annotations

import json
import tempfile
import unicodedata
import unittest
from pathlib import Path
from types import SimpleNamespace

from v2_pipeline.eval.dev_qualification_age_probe import (
    load_qualification_profiles,
    predict_qualification_age,
)


def _norm(text: str) -> str:
    import re
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def _clause(article_id: str, text: str, version: str = "v1") -> dict:
    return {
        "article_id": article_id,
        "doc_id": "manual",
        "version_id": version,
        "text": text,
    }


class FakeRetriever:
    def __init__(self, clauses: dict, order: list[str] | None = None):
        self.bundle = SimpleNamespace(clause=clauses.__getitem__)
        self.order = order or list(clauses)

    def ranking_bm25(self, query: str, top_k: int = 12):
        return [
            {"article_id": article_id, "rank": rank}
            for rank, article_id in enumerate(self.order[:top_k], start=1)
        ]


def _profile() -> dict:
    return {
        "intent_any": ["年龄", "岁数", "放宽"],
        "premise_all": ["驾驶资格", "准驾"],
        "scope_required": [
            ["城际", "市域", "内燃", "动车组"],
            ["跨线", "地铁", "司机", "驾驶"],
        ],
        "scope_excluded": ["货运", "货物"],
        "categories": [
            {
                "code": "A1",
                "evidence_all": ["动力分散型"],
                "required_any_groups": [["城际", "市域"], ["跨线", "地铁"]],
                "excluded_any": ["集中型"],
            },
            {
                "code": "A2",
                "evidence_all": ["动力集中型"],
                "required_any_groups": [["内燃", "柴油"]],
                "excluded_any": ["分散型"],
            },
        ],
        "rule_all": ["年龄", "周岁", "延长"],
        "rule_query_terms": ["年龄", "操作资格", "上限"],
    }


DEFINITION = (
    "第七条 驾驶资格准驾车型分为："
    "A1 类：准驾动力分散型电动车组；"
    "A2 类：准驾动力集中型内燃动车组。"
)
RULE = (
    "第十一条 年龄在20周岁至47周岁，"
    "申请A1类操作资格的年龄上限可以延长至51周岁，"
    "申请A2类操作资格的年龄上限可以延长至53周岁；"
)
QUESTION_A1 = "城际铁路跨线到地铁的司机，年龄上限能不能放宽？"
QUESTION_A2 = "开内燃动车组的司机，年龄上限能不能放宽？"


class QualificationAgeProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = Path(self.tmp.name) / "profiles.json"
        path.write_text(json.dumps({"profiles": [_profile()]}, ensure_ascii=False), encoding="utf-8")
        self.profiles = load_qualification_profiles(path)
        self.clauses = {
            "definition": _clause("definition", DEFINITION),
            "rule": _clause("rule", RULE),
            "wrong_version": _clause("wrong_version", RULE, "v0"),
            "same_article": _clause("same_article", DEFINITION + RULE),
        }
        self.retriever = FakeRetriever(self.clauses)
        self.hop1 = [{"article_id": "definition"}]
        self.profile_counter = 0

    def _load_profiles(self, profile):
        self.profile_counter += 1
        path = Path(self.tmp.name) / ("profile-%d.json" % self.profile_counter)
        path.write_text(json.dumps({"profiles": [profile]}, ensure_ascii=False), encoding="utf-8")
        return load_qualification_profiles(path)

    def _predict(self, question: str, order: list[str] | None = None):
        self.retriever.order = order or ["rule", "wrong_version"]
        return predict_qualification_age(question, self.retriever, self.hop1, self.profiles)

    def test_default_range_and_exception_apply(self):
        result = self._predict(QUESTION_A1)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["age_min"], 20)
        self.assertEqual(result["age_max"], 51)
        self.assertTrue(result["exception_applied"])
        self.assertEqual(result["bridge"], "A1")
        self.assertTrue(result["outside_first_hop"])
        self.assertIn(result["rule"]["quote"], RULE)
        self.assertEqual(result["premise"]["quote"], DEFINITION)
        self.assertIn("A1", result["answer"])

    def test_other_category_uses_base_range_without_exception(self):
        self.clauses["rule"]["text"] = (
            "第十一条 年龄在20周岁至47周岁，"
            "申请A1类操作资格的年龄上限可以延长至51周岁；"
        )
        result = self._predict(QUESTION_A2)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["bridge"], "A2")
        self.assertEqual(result["age_min"], 20)
        self.assertEqual(result["age_max"], 47)
        self.assertFalse(result["exception_applied"])

    def test_wrong_version_rule_is_partial(self):
        result = self._predict(QUESTION_A1, order=["wrong_version"])
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["reason"], "same_version_rule_unresolved")
        self.assertIsNone(result["age_min"])
        self.assertIsNone(result["age_max"])

    def test_missing_scope_after_definition_is_partial(self):
        result = self._predict("司机的年龄上限能不能放宽？")
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["reason"], "scope_missing")

    def test_mutually_matching_categories_are_partial(self):
        result = self._predict("城际铁路跨线到地铁的内燃动车组司机，年龄上限能不能放宽？")
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["reason"], "category_ambiguous")

    def test_unknown_extra_age_condition_is_partial(self):
        self.clauses["rule"]["text"] = (
            "第十一条 年龄在20周岁至47周岁，"
            "申请A1类操作资格的年龄上限可以延长至51周岁，"
            "特殊情形可以延长至60周岁；"
        )
        result = self._predict(QUESTION_A1, order=["rule"])
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["reason"], "unrecognized_age_condition")
        self.assertIsNone(result["age_max"])

    def test_evidence_in_another_category_is_partial(self):
        profile = _profile()
        profile["categories"][0]["evidence_all"] = ["动力集中型"]
        path = Path(self.tmp.name) / "wrong-evidence.json"
        path.write_text(json.dumps({"profiles": [profile]}, ensure_ascii=False), encoding="utf-8")
        profiles = load_qualification_profiles(path)
        result = predict_qualification_age(QUESTION_A1, self.retriever, self.hop1, profiles)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["reason"], "category_evidence_missing")

    def test_explicit_category_code_is_unhandled(self):
        result = self._predict("A1类司机的年龄上限能不能放宽？")
        self.assertEqual(result["status"], "UNHANDLED")
        self.assertEqual(result["reason"], "already_named_category")

    def test_invalid_profile_code_is_rejected(self):
        profile = _profile()
        profile["categories"][0]["code"] = "a1"
        path = Path(self.tmp.name) / "bad-code.json"
        path.write_text(json.dumps({"profiles": [profile]}, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ValueError):
            load_qualification_profiles(path)


    def test_source_binding_selects_unique_top4_definition(self):
        self.clauses["other_definition"] = _clause("other_definition", DEFINITION, "v2")
        profile = _profile()
        profile["source"] = {"doc_id": "manual", "version_id": "v1"}
        profiles = self._load_profiles(profile)
        self.retriever.order = ["rule"]
        result = predict_qualification_age(
            QUESTION_A1,
            self.retriever,
            [{"article_id": "definition"}, {"article_id": "other_definition"}],
            profiles,
        )
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["premise"]["article_id"], "definition")

    def test_source_not_in_top4_is_unhandled(self):
        profile = _profile()
        profile["source"] = {"doc_id": "manual", "version_id": "v9"}
        profiles = self._load_profiles(profile)
        result = predict_qualification_age(QUESTION_A1, self.retriever, self.hop1, profiles)
        self.assertEqual(result["status"], "UNHANDLED")
        self.assertEqual(result["reason"], "definition_unresolved")

    def test_no_source_multiple_definitions_is_partial(self):
        self.clauses["other_definition"] = _clause("other_definition", DEFINITION, "v2")
        result = predict_qualification_age(
            QUESTION_A1,
            self.retriever,
            [{"article_id": "definition"}, {"article_id": "other_definition"}],
            self.profiles,
        )
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["reason"], "definition_ambiguous")

    def test_next_non_age_field_does_not_break(self):
        self.clauses["rule"]["text"] = RULE + "其他事项按照有关规定执行；"
        result = self._predict(QUESTION_A1, order=["rule"])
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["age_max"], 51)

    def test_next_age_field_is_additional(self):
        self.clauses["rule"]["text"] = RULE + "其他型号上限延长至60周岁；"
        result = self._predict(QUESTION_A1, order=["rule"])
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["reason"], "additional_age_field")

    def test_age_field_quote_preserves_original_newline(self):
        text = (
            "第十一条 年龄在20\n周岁至47周岁，"
            "申请A1类操作资格的年龄上限可以延长至51\n周岁；"
        )
        self.clauses["rule"]["text"] = text
        result = self._predict(QUESTION_A1, order=["rule"])
        self.assertEqual(result["status"], "COMPLETE")
        self.assertIn(result["rule"]["quote"], text)
        self.assertIn("\n", result["rule"]["quote"])

    def test_exception_comma_not_swallowed(self):
        self.clauses["rule"]["text"] = (
            "第十一条 年龄在20周岁至47周岁，"
            "申请A1类，操作资格的年龄上限可以延长至51周岁；"
        )
        result = self._predict(QUESTION_A1, order=["rule"])
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["reason"], "unrecognized_age_condition")

    def test_optional_item_number_is_allowed(self):
        self.clauses["rule"]["text"] = (
            "第十一条 （一）年龄在20周岁至47周岁，"
            "申请A1类操作资格的年龄上限可以延长至51周岁；"
        )
        result = self._predict(QUESTION_A1, order=["rule"])
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["age_max"], 51)

    def test_rule_header_does_not_conflate_training_and_age(self):
        profile = _profile()
        profile["rule_all"].append("应当具备下列条件：")
        self.profiles = self._load_profiles(profile)
        self.clauses["rule"]["text"] = (
            "第十一条 应当具备下列条件：（一）年龄在20周岁至47周岁，"
            "申请A1类操作资格的年龄上限可以延长至51周岁；（二）参加训练三年以上。"
        )
        result = self._predict(QUESTION_A1, order=["rule"])
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["age_max"], 51)
        self.assertNotIn("训练", result["rule"]["quote"])

    def test_exception_with_unverified_subject_does_not_apply(self):
        self.clauses["rule"]["text"] = RULE.replace("A1类操作资格", "A1类经额外审批的操作资格")
        result = self._predict(QUESTION_A1, order=["rule"])
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["reason"], "unrecognized_age_condition")

    def test_invalid_source_missing_version_is_rejected(self):
        profile = _profile()
        profile["source"] = {"doc_id": "manual"}
        with self.assertRaises(ValueError):
            self._load_profiles(profile)


if __name__ == "__main__":
    unittest.main()
