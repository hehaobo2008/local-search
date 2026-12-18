"""Evidence validation regressions for the local handbook path."""

from types import SimpleNamespace
import unittest

from v2_pipeline.eval.dev_manual_qa import answer_manual


class FakeRetriever:
    def __init__(self, text_by_id, first):
        self.clauses = {
            key: {"article_id": key, "doc_id": "manual", "version_id": "v1", "text": text}
            for key, text in text_by_id.items()
        }
        self.bundle = SimpleNamespace(clause=self.clauses.__getitem__)
        self.first = first

    def ranking_rrf(self, question, top_k):
        return [{"article_id": key} for key in self.first][:top_k]

    def ranking_bm25(self, question, top_k):
        return [{"article_id": key} for key in self.clauses][:top_k]


class FakeModel:
    def __init__(self, *replies):
        self.replies = iter(replies)

    def generate(self, prompt, **kwargs):
        return SimpleNamespace(parsed=next(self.replies), error="", invalid_reason="")


class ManualQaTest(unittest.TestCase):
    def setUp(self):
        self.question = "带有圆标的宣传页交给谁核对？"
        self.retriever = FakeRetriever(
            {"a": "带有圆标的宣传页应登记为复核件。", "b": "复核件由校对员核对。"},
            ["a"],
        )

    def test_retrieves_linked_rule_outside_first_pass(self):
        model = FakeModel({"answer": "校对员"}, {"support": "P1"}, {"match": "YES"})
        result = answer_manual(self.question, self.retriever, model)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["bridge"], "复核件")
        self.assertEqual(result["first_ids"], ["a"])
        self.assertEqual([item["article_id"] for item in result["evidence"]], ["a", "b"])
        self.assertEqual(result["evidence"][1]["quote"], "复核件由校对员核对。")

    def test_approval_does_not_prove_payment(self):
        model = FakeModel({"answer": "校对员"})
        result = answer_manual("带有圆标的宣传页核对费付给谁？", self.retriever, model)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertFalse(result["evidence"])

    def test_rejects_conflicting_rules_even_if_an_answer_is_quoted(self):
        self.retriever.clauses["c"] = {"article_id": "c", "doc_id": "manual", "version_id": "v1",
                                       "text": "复核件由接收员核对。"}
        result = answer_manual(self.question, self.retriever, FakeModel({"answer": "校对员"}))
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["reason"], "support_conflict")


if __name__ == "__main__":
    unittest.main()
