import json
import unittest

from v2_pipeline.builder.slot_experiments.build_slot_review_artifacts import (
    build_original_report, build_review_report, select_original_auto,
    DEFAULT_ORIGINAL, DEFAULT_SOURCE,
)


@unittest.skipUnless(DEFAULT_SOURCE.is_file(), "local slot review data not supplied")
class SlotReviewArtifactTest(unittest.TestCase):
    def test_preserves_fourteen_matches_and_two_auto_candidates(self):
        with open(DEFAULT_SOURCE, "r", encoding="utf-8") as handle:
            source = json.load(handle)
        matches, automatic = select_original_auto(source)
        self.assertEqual(len(matches), 14)
        self.assertEqual(len(automatic), 2)
        self.assertEqual({item["source_article_id"] for item in automatic},
                         {"rail_07_art038", "rail_13_art012"})

    def test_manual_review_does_not_prove_a_qualified_implicit_question(self):
        with open(DEFAULT_SOURCE, "r", encoding="utf-8") as handle:
            source = json.load(handle)
        matches, automatic = select_original_auto(source)
        original = build_original_report(source, DEFAULT_SOURCE, matches, automatic)
        review = build_review_report(original, DEFAULT_ORIGINAL)
        eligibility = review["question_authoring_eligibility"]
        self.assertEqual(eligibility["candidate_for_manual_judgment_count"], 1)
        self.assertEqual(eligibility["not_eligible_count"], 1)
        self.assertEqual(eligibility["proven_qualified_count"], 0)
        self.assertFalse(eligibility["proven_qualified_implicit_question"])
        self.assertFalse(review["overall"]["default_config_advanced"])
        self.assertFalse(review["overall"]["full_corpus_extraction_advanced"])


if __name__ == "__main__":
    unittest.main()