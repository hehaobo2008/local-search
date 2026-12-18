import unittest
from types import SimpleNamespace

from v2_pipeline.eval.dev_structured_bridge_probe import predict_stage_chain


SEQUENCE = "第八条 供应商资格审核分为资料核验、现场复核、终审签批三个阶段。简化项目可以合并审核阶段。"


class Retriever:
    def __init__(self, clauses):
        self.bundle = SimpleNamespace(clause=clauses.__getitem__)
        self.clauses = clauses
        self.queries = []

    def ranking_bm25(self, query, top_k):
        self.queries.append(query)
        return [{"article_id": key, "rank": rank}
                for rank, key in enumerate(self.clauses, 1)][:top_k]


def article(key, text, doc="rules", version="current"):
    return {"article_id": key, "doc_id": doc, "version_id": version, "text": text}


class OrderedStageProbeTests(unittest.TestCase):
    def test_rule_is_about_the_resolved_stage_in_the_same_version(self):
        clauses = {
            "premise": article("premise", SEQUENCE),
            "old": article("old", "终审签批由旧审批组组织。", version="old"),
            "other": article("other", "终审签批由外部审批组组织。", doc="other"),
            "condition": article("condition", "现场复核在终审签批后由审查岗组织。"),
            "rule": article("rule", "终审签批由授权小组按照职责范围组织实施。"),
        }
        retriever = Retriever(clauses)
        result = predict_stage_chain("供应商资格审核最后一关由谁组织？", retriever, [{"article_id": "premise"}])
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["bridge"], "终审签批")
        self.assertEqual(result["answer"], "授权小组")
        self.assertEqual(result["premise"]["article_id"], "premise")
        self.assertEqual(result["rule"]["article_id"], "rule")
        self.assertTrue(result["outside_first_hop"])

    def test_inspection_rule_has_to_define_the_selected_step(self):
        clauses = {
            "premise": article("premise", SEQUENCE),
            "mention": article("mention", "现场复核是在资料核验完成后对现场条件进行检查确认的过程。"),
            "rule": article("rule", "资料核验是对资质文件和签署记录完成情况进行检查确认的过程。"),
        }
        result = predict_stage_chain("供应商资格审核排在头一个阶段主要检查什么？",
                                     Retriever(clauses), [{"article_id": "premise"}])
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["rule"]["article_id"], "rule")

    def test_out_of_range_and_explicit_exception_are_not_completed(self):
        retriever = Retriever({"premise": article("premise", SEQUENCE)})
        hop = [{"article_id": "premise"}]
        result = predict_stage_chain("供应商资格审核第五个阶段由谁组织？", retriever, hop)
        self.assertEqual(result["reason"], "ordinal_out_of_range")
        result = predict_stage_chain("简化项目的供应商资格审核最后一关由谁组织？", retriever, hop)
        self.assertEqual(result["reason"], "sequence_exception_applies")
        self.assertEqual(retriever.queries, [])

    def test_compound_and_unknown_facets_are_not_handled(self):
        retriever = Retriever({"premise": article("premise", SEQUENCE)})
        for question in (
            "供应商资格审核分几个阶段，以及第一阶段检查什么？",
            "供应商资格审核最后一关把文件发到什么邮箱？",
        ):
            with self.subTest(question=question):
                result = predict_stage_chain(question, retriever, [{"article_id": "premise"}])
                self.assertEqual(result["status"], "UNHANDLED")
        self.assertEqual(retriever.queries, [])

    def test_conflicting_same_version_rules_do_not_create_a_complete_group(self):
        clauses = {
            "premise": article("premise", SEQUENCE),
            "one": article("one", "终审签批由授权小组组织。"),
            "two": article("two", "终审签批由现场小组组织。"),
        }
        result = predict_stage_chain("供应商资格审核最后一关由谁组织？",
                                     Retriever(clauses), [{"article_id": "premise"}])
        self.assertEqual(result["status"], "PARTIAL")
        self.assertNotIn("rule", result)


if __name__ == "__main__":
    unittest.main()
