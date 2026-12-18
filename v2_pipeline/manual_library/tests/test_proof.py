import unittest
from types import SimpleNamespace

from v2_pipeline.manual_library.proof import plan_sources, review_sources


class Fixed:
    def __init__(self, answer):
        self.answer = answer

    def generate(self, *args, **kwargs):
        return SimpleNamespace(parsed=self.answer, error="", invalid_reason="", meta={})


class ProofProperties(unittest.TestCase):
    def setUp(self):
        self.p = [{"id": "S1", "location": "1", "text": "前提甲。取乙。"},
                  {"id": "S2", "location": "2", "kind": "code", "text": "K = {\n  Z: 1\n}"}]
        self.intent = {"facts": ["甲"], "needs": ["结果"], "queries": []}

    def select(self, basis, results):
        return plan_sources(Fixed({"status": "COMPLETE", "basis": basis, "results": results}),
                            "Q", self.intent, self.p)

    def test_select_addresses_and_recover_both_originals_without_model_transcription(self):
        basis = [{"key": key, "role": "R"} for key in ["S1.1", "S1.2", "S2.1"]]
        result = self.select(basis, ["S1.2", "S2.1"])
        self.assertEqual([c["quote"] for c in result["citations"]], [p["text"] for p in self.p])
        self.assertEqual(result["answer_quotes"], ["取乙。", self.p[1]["text"]])

    def test_cannot_publish_unselected_result_or_foreign_pointer(self):
        valid = [{"key": "S1.1", "role": "R"}]
        self.assertFalse(self.select(valid, ["S2.1"])["answer_quotes"])
        self.assertFalse(self.select(valid + [{"key": "S9.1", "role": "R"}], [])["citations"])

    def test_reviewer_cannot_skip_a_condition_or_use_an_unauthorized_witness(self):
        cited = [{"id": "S1", "quote": self.p[0]["text"], "role": "R"}]
        covered = {"verdict": "COVERED", "sources": ["S1"]}
        for checks, expected in (({"R1": covered}, "INCOMPLETE"),
                                 ({"R1": covered, "R2": {"verdict": "COVERED", "sources": ["S9"]}}, "INCOMPLETE"),
                                 ({"R1": covered, "R2": covered}, "SUPPORTED")):
            audited = review_sources(Fixed({"checks": checks, "verdict": "SUPPORTED"}), "Q",
                                     self.intent, self.p, cited, "乙")
            self.assertEqual(audited["verdict"], expected)
