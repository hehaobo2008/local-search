import json
import unittest
from pathlib import Path

from v2_pipeline.builder.corpus_verifier import verify_corpus
from v2_pipeline.builder.hash_utils import read_json, sha256_file
from v2_pipeline.builder.model_manifests import verify_pc_model

ROOT = Path(__file__).resolve().parents[3]
ARTIFACT_DIR = ROOT / "v2_pipeline" / "builder" / "artifacts"
CANDIDATE_DIR = ROOT / "v2_pipeline" / "builder" / "artifacts_term_scope_candidate_20261129"
MODEL_DIR = ROOT / "work" / "models" / "bge-small-zh-v1.5"
PC_MANIFEST = ROOT / "docs" / "bge-small-zh-v1.5-MODEL_MANIFEST.json"
MOBILE_MANIFEST = (ROOT / "harmony_native" / "entry" / "src" / "main" / "resources" /
                   "rawfile" / "embedding" / "model-manifest.json")
REFERENCE_RECORDS = (ROOT / "work" / "local_search_20261109" / "fair_product_next" /
                     "ls20_profile" / "index_v1" / "records.jsonl")


class RealAssetBuildTest(unittest.TestCase):
    @unittest.skipUnless((ARTIFACT_DIR / "ls_corpus.db").is_file()
                         and (ARTIFACT_DIR / "build_report.json").is_file(),
                         "real artifacts not built")
    def test_real_artifact_structure_and_hashes(self):
        report = read_json(ARTIFACT_DIR / "build_report.json")
        sums = read_json(ARTIFACT_DIR / "SHA256SUMS.json")
        self.assertEqual(report["assets"]["counts"]["articles"], 1008)
        self.assertEqual(report["assets"]["counts"]["documents"], 20)
        self.assertEqual(sha256_file(ARTIFACT_DIR / "ls_corpus.db"), sums["files"]["ls_corpus.db"])
        self.assertEqual(sha256_file(ARTIFACT_DIR / "vectors.f32"), sums["files"]["vectors.f32"])
        result = verify_corpus(ARTIFACT_DIR / "ls_corpus.db", ARTIFACT_DIR / "vectors.f32", 1008, 20,
                               MOBILE_MANIFEST, 5, REFERENCE_RECORDS)
        checks = {item["code"]: item for item in result["checks"]}
        self.assertEqual(result["counts"]["articles"], 1008)
        self.assertEqual(result["meta"]["pc_onnx_sha256_verified"], "true")
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(checks["TERM_BRIDGE_SOURCE_TERM_EXACT"]["status"], "PASS")
        self.assertEqual(checks["TERM_BRIDGE_TARGET_SCOPE_EXACT"]["status"], "FAIL")
        self.assertTrue(checks["TERM_BRIDGE_TARGET_SCOPE_EXACT"]["detail"].startswith("violations=6 "))
        self.assertEqual(checks["TERM_BRIDGE_SAME_DOC_VERSION_BLOCKED"]["status"], "PASS")
        self.assertEqual(checks["TERM_BRIDGE_DF_EXACT"]["status"], "PASS")

    @unittest.skipUnless((CANDIDATE_DIR / "ls_corpus.db").is_file()
                         and (CANDIDATE_DIR / "SHA256SUMS.json").is_file(),
                         "term-scope candidate not built")
    def test_term_scope_candidate_passes_independent_checks(self):
        sums = read_json(CANDIDATE_DIR / "SHA256SUMS.json")
        self.assertEqual(sha256_file(CANDIDATE_DIR / "ls_corpus.db"), sums["files"]["ls_corpus.db"])
        self.assertEqual(sha256_file(CANDIDATE_DIR / "vectors.f32"), sums["files"]["vectors.f32"])
        result = verify_corpus(CANDIDATE_DIR / "ls_corpus.db", CANDIDATE_DIR / "vectors.f32", 1008, 20,
                               MOBILE_MANIFEST, 5, REFERENCE_RECORDS)
        checks = {item["code"]: item for item in result["checks"]}
        self.assertNotEqual(result["status"], "FAILED")
        self.assertEqual(result["counts"]["links"]["term_bridge"], 0)
        self.assertEqual(checks["TERM_BRIDGE_SOURCE_TERM_EXACT"]["status"], "PASS")
        self.assertEqual(checks["TERM_BRIDGE_TARGET_SCOPE_EXACT"]["status"], "PASS")
        self.assertEqual(checks["TERM_BRIDGE_SAME_DOC_VERSION_BLOCKED"]["status"], "PASS")
        self.assertEqual(checks["TERM_BRIDGE_DF_EXACT"]["status"], "PASS")

    @unittest.skipUnless(MODEL_DIR.is_dir() and PC_MANIFEST.is_file(), "PC model assets unavailable")
    def test_pc_onnx_manifest_hash(self):
        result = verify_pc_model(MODEL_DIR, PC_MANIFEST)
        self.assertTrue(result["onnx_matches"])
        self.assertTrue(result["tokenizer_matches"])


if __name__ == "__main__":
    unittest.main()