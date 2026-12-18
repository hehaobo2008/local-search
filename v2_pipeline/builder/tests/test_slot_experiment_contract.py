import unittest

from v2_pipeline.builder.slot_experiments.run_slot_experiment import build_candidates

CONFIG = {
    "df_min": 2,
    "df_max": 5,
    "min_scope_len": 2,
    "max_scope_len": 20,
    "require_source_definition_cue": True,
    "reject_target_definition_clause": True,
    "require_scope_in_target_text": True,
    "require_term_in_source_text": True,
    "strong_definition_cues": ["所称", "是指", "系指", "称为", "分为", "包括"],
}


def slot(article_id, doc_id, text, scope_tag, defined_terms, version_id="v1"):
    return {
        "article_id": article_id,
        "doc_id": doc_id,
        "version_id": version_id,
        "text": text,
        "scope_tag": scope_tag,
        "scope_valid": True,
        "defined_terms": defined_terms,
    }


def clause(article_id, doc_id, text):
    return {"article_id": article_id, "doc_id": doc_id, "version_id": "v1", "text": text}


def build(slots, all_clauses, reference_pairs=None):
    return build_candidates(slots, all_clauses, reference_pairs or set(), CONFIG)


class SlotExperimentCandidateRuleTest(unittest.TestCase):
    def setUp(self):
        self.source = slot("d1_art001", "d1", "本办法所称试块，是指混凝土试块。", "", ["试块"])
        self.target = slot("d1_art002", "d1", "试块在浇筑后应当养护。", "试块", [])
        self.extra = [
            clause("d1_art003", "d1", "试块应当标识。"),
            clause("d1_art004", "d1", "试块应当留样。"),
        ]

    def test_legal_strong_definition_candidate_is_accepted(self):
        result = build([self.source, self.target], [self.source, self.target, *self.extra])
        self.assertEqual(result["accepted_pairs"], 1)
        candidate = result["accepted"][0]
        self.assertTrue(candidate["exact_equal"])
        self.assertEqual(candidate["df_count"], 4)
        self.assertFalse(candidate["direct_reference"])
        self.assertEqual(candidate["source_definition_cues"], ["所称", "是指"])

    def test_source_without_definition_cue_is_rejected(self):
        source = slot("d1_art001", "d1", "铁路运输企业应当维护试块。", "", ["试块"])
        result = build([source, self.target], [source, self.target, *self.extra])
        self.assertEqual(result["accepted_pairs"], 0)
        self.assertEqual(result["rejected"][0]["reject_reasons"], ["source_not_definition"])

    def test_target_definition_clause_is_rejected(self):
        target = slot("d1_art002", "d1", "本办法所称试块，是指混凝土试块。", "试块", ["试块"])
        result = build([self.source, target], [self.source, target, *self.extra])
        self.assertEqual(result["accepted_pairs"], 0)
        self.assertIn("target_is_definition_clause", result["rejected"][0]["reject_reasons"])

    def test_df_out_of_range_is_rejected(self):
        extras = [clause(f"d1_art{index:03d}", "d1", "试块应当记录。") for index in range(3, 8)]
        result = build([self.source, self.target], [self.source, self.target, *extras])
        self.assertEqual(result["accepted_pairs"], 0)
        self.assertIn("df_out_of_range", result["rejected"][0]["reject_reasons"])

    def test_direct_reference_is_rejected(self):
        reference_pairs = {frozenset((self.source["article_id"], self.target["article_id"]))}
        result = build([self.source, self.target], [self.source, self.target, *self.extra], reference_pairs)
        self.assertEqual(result["accepted_pairs"], 0)
        self.assertIn("direct_reference", result["rejected"][0]["reject_reasons"])


if __name__ == "__main__":
    unittest.main()