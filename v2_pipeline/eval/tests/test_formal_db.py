"""正式入口的离线可复现检查：DB/向量/词流/切分/链候选/模型身份隔离。"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from v2_pipeline.eval.db_corpus import (
    DEFAULT_BUILDER_ARTIFACTS,
    BuilderVerificationError,
    db_split_manifest,
    load_db_bundle,
    verify_builder_artifacts,
)
from v2_pipeline.eval.formal_chains import build_chain_candidates
from v2_pipeline.eval.formal_generation import MIN_COUNTS, generate_formal_questions
from v2_pipeline.eval.formal_model import (
    TargetModelUnavailable,
    build_formal_model_identity,
    require_target_model,
    target_model_status,
)
from v2_pipeline.eval.local_model import PINNED_MODEL

BUILDER_ERROR = None
try:
    IDENTITY = verify_builder_artifacts(DEFAULT_BUILDER_ARTIFACTS)
    BUNDLE = load_db_bundle(DEFAULT_BUILDER_ARTIFACTS)
except Exception as exc:  # artifact absent in a clean checkout
    IDENTITY = None
    BUNDLE = None
    BUILDER_ERROR = str(exc)


class BuilderIdentityTest(unittest.TestCase):
    def setUp(self):
        if IDENTITY is None:
            self.skipTest("builder artifacts unavailable: %s" % BUILDER_ERROR)

    def test_identity_values(self):
        self.assertEqual(IDENTITY["article_count"], 1008)
        self.assertEqual(IDENTITY["document_count"], 20)
        self.assertEqual(IDENTITY["chapter_count"], 138)
        self.assertEqual(IDENTITY["vector_rows"], 1008)
        self.assertEqual(IDENTITY["vector_dim"], 512)
        self.assertEqual(IDENTITY["vectors_bytes"], 1008 * 512 * 4)
        self.assertEqual(IDENTITY["token_flow_mismatches"], 0)
        self.assertEqual(
            IDENTITY["db_sha256"],
            "4a69e3c73e0cd30f41f836eeee604f4245e065f6b799ed43cee12010a86983b4",
        )
        self.assertEqual(
            IDENTITY["vectors_sha256"],
            "fcb6c3f69be4f6324909592ce9def342fe339048bb6126feeb4fb22082518c08",
        )
        self.assertEqual(IDENTITY["link_counts"], {"neighbor": 1740, "reference": 43, "term_bridge": 6})

    def test_split_is_document_physical(self):
        split = db_split_manifest(BUNDLE)
        self.assertEqual(len(split["documents"]), 20)
        self.assertEqual(len(split["eval_doc_ids"]) + len(split["pool_doc_ids"]), 20)
        self.assertFalse(set(split["eval_article_ids"]) & set(split["pool_article_ids"]))
        for doc in split["documents"]:
            self.assertIn(doc["split"], ("eval", "pool"))
            self.assertGreater(doc["article_count"], 0)

    def test_chain_candidates_from_eval_docs(self):
        candidates = build_chain_candidates(BUNDLE, limit_multihop=8, limit_single=4, limit_broken=3)
        counts = candidates["counts"]
        # 单条/断链/无答案仍须满足最低数量；隐性多跳改由下方资格不变量与真实计数把关，
        # 因为默认冻结图（artifacts，scope_tag 均为占位/版本快照）在严格 scope 等值下
        # 不应产出任何正式多跳候选——如实为 0，不放松条件凑数。
        for category in ("single", "broken_chain", "no_answer"):
            self.assertGreaterEqual(counts[category], MIN_COUNTS[category], (category, counts))
        eval_ids = set(BUNDLE.ids_by_split("eval"))
        reference_pairs = {
            frozenset((link["from_id"], link["to_id"]))
            for link in BUNDLE.links if link["link_type"] == "reference"
        }
        for chain in candidates["chains"]:
            for article_id in chain["required_ids"]:
                self.assertIn(article_id, eval_ids)
            if chain["category"] == "implicit_multihop":
                left, right = (BUNDLE.clause(article_id) for article_id in chain["required_ids"])
                self.assertNotEqual(left["chapter_key"], right["chapter_key"])
                kind = chain["provenance"]["type"]
                self.assertIn(kind, ("term_bridge", "curated_semantic"))
                self.assertNotIn(frozenset(chain["required_ids"]), reference_pairs)
                if kind == "term_bridge":
                    bridge = chain["provenance"]["bridge_term"].strip()
                    defined = set(json.loads(left.get("defined_terms_json") or "[]"))
                    self.assertIn(bridge, defined)
                    self.assertEqual(right.get("scope_tag", "").strip(), bridge)
                    self.assertNotEqual(bridge, "同版适用范围")
                    self.assertNotIn("snapshot:", right.get("scope_tag", ""))
                else:
                    self.assertEqual(left.get("scope_tag", ""), right.get("scope_tag", ""))
                    self.assertNotEqual(left.get("scope_tag", ""), "同版适用范围")
                    self.assertNotIn("snapshot:", left.get("scope_tag", ""))
                if left["doc_id"] == right["doc_id"]:
                    self.assertEqual(left["version_id"], right["version_id"])
        self.assertEqual(
            counts["implicit_multihop"], 0, candidates.get("multihop_diagnostics")
        )
        self.assertEqual(
            counts["implicit_multihop"],
            candidates["multihop_diagnostics"]["eligible"],
        )

    def test_vector_tamper_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "artifacts"
            root.mkdir()
            for name in ("ls_corpus.db", "vectors.f32", "SHA256SUMS.json",
                         "verification_report.json", "metadata_cache.jsonl", "build_report.json"):
                shutil.copy2(DEFAULT_BUILDER_ARTIFACTS / name, root / name)
            verify_builder_artifacts(root)
            vectors = root / "vectors.f32"
            data = bytearray(vectors.read_bytes())
            data[0] ^= 0x01
            vectors.write_bytes(bytes(data))
            with self.assertRaises(BuilderVerificationError):
                verify_builder_artifacts(root)


class LegacyCurationIdentityTest(unittest.TestCase):
    def test_generate_eval_set_separates_pinned_and_actual_models(self):
        try:
            from v2_pipeline.eval.corpus_source import asset_root, CORPUS_RELATIVE
            if not (asset_root() / CORPUS_RELATIVE).is_file():
                self.skipTest("local corpus not supplied")
            from v2_pipeline.eval.question_generation import generate_eval_set
            with tempfile.TemporaryDirectory() as tmp:
                result = generate_eval_set(tmp, backend="template", max_multihop=7)
                curation = result["generation"]["curation"]
                separated = curation["model_identity_separated"]
                self.assertEqual(separated["requested_generator"], PINNED_MODEL)
                self.assertFalse(separated["formal_eligible"])
                self.assertIn("legacy generator path", separated["formal_ineligible_reason"])
                self.assertEqual(
                    curation["models_used"]["pinned_target"], PINNED_MODEL
                )
        except Exception as exc:
            if "local corpus asset unavailable" in str(exc):
                self.skipTest(str(exc))
            raise


class FormalModelIdentityTest(unittest.TestCase):
    def test_no_mixing_between_pinned_generator_and_decision(self):
        good = build_formal_model_identity(
            PINNED_MODEL, PINNED_MODEL, PINNED_MODEL, PINNED_MODEL, False
        )
        self.assertTrue(good["formal_eligible"])
        self.assertFalse(good["substitute_used"])
        substitute = build_formal_model_identity(
            PINNED_MODEL, "qwen3.5:9b", PINNED_MODEL, PINNED_MODEL, False
        )
        self.assertFalse(substitute["formal_eligible"])
        self.assertIn("generator_not_target", substitute["formal_ineligible_reasons"])
        template = build_formal_model_identity(
            PINNED_MODEL, PINNED_MODEL, PINNED_MODEL, PINNED_MODEL, True
        )
        self.assertFalse(template["formal_eligible"])
        self.assertIn("template_fallback_used", template["formal_ineligible_reasons"])

    def test_target_model_gate_and_generation_do_not_fallback(self):
        status = target_model_status(PINNED_MODEL)
        self.assertEqual(status["required_model"], PINNED_MODEL)
        if not status["exact_available"]:
            with self.assertRaises(TargetModelUnavailable) as ctx:
                require_target_model(PINNED_MODEL, stage="generation")
            self.assertEqual(ctx.exception.detail["code"], "TARGET_MODEL_UNAVAILABLE")
            if BUNDLE is not None:
                candidates = build_chain_candidates(BUNDLE, limit_multihop=8)
                with tempfile.TemporaryDirectory() as tmp:
                    with self.assertRaises(TargetModelUnavailable):
                        generate_formal_questions(Path(tmp), BUNDLE, candidates, PINNED_MODEL)
        else:
            self.assertTrue(status["exact_available"])


if __name__ == "__main__":
    unittest.main()