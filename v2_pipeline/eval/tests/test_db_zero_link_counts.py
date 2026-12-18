import json
import shutil
import tempfile
import unittest
from pathlib import Path

from v2_pipeline.eval.db_corpus import BuilderVerificationError, load_db_bundle, verify_builder_artifacts


BUILDER_CANDIDATE = (
    Path(__file__).resolve().parents[2] / "builder" / "artifacts_term_scope_candidate_20261129"
)


@unittest.skipUnless(BUILDER_CANDIDATE.is_dir(), "local candidate corpus not supplied")
class ZeroLinkCountsTests(unittest.TestCase):
    def test_scope_filtered_corpus_loads_with_no_bridge_edges(self):
        bundle = load_db_bundle(BUILDER_CANDIDATE)
        self.assertEqual(bundle.identity["link_counts"]["term_bridge"], 0)
        self.assertFalse(any(row["link_type"] == "term_bridge" for row in bundle.links))

    def test_incorrect_nonzero_manifest_count_is_still_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "candidate"
            shutil.copytree(BUILDER_CANDIDATE, root)
            manifest_path = root / "SHA256SUMS.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["build"]["link_counts"]["term_bridge"] = 1
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(BuilderVerificationError, "link counts mismatch"):
                verify_builder_artifacts(root)


if __name__ == "__main__":
    unittest.main()
