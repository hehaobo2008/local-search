import hashlib
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from v2_pipeline.builder.bge_onnx_embedder import DeterministicFixtureEmbedder, document_embedding_text
from v2_pipeline.builder.clause_link_builder import (build_neighbor_links, build_reference_links,
                                                     build_term_bridge_links, link_counts)
from v2_pipeline.builder.clause_metadata_extractor import ClauseMetadataExtractor
from v2_pipeline.builder.corpus_assets import load_article_assets
from v2_pipeline.builder.corpus_database_writer import (build_corpus_database, logical_digest,
                                                        write_vectors_f32)
from v2_pipeline.builder.corpus_verifier import verify_corpus
from v2_pipeline.builder.hash_utils import sha256_file, write_json

ROOT = Path(__file__).resolve().parents[3]
TEST_ROOT = ROOT / "v2_pipeline" / "builder" / "tests"
CONTRACT_SQL = ROOT / "contracts" / "corpus_schema.sql"


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class CorpusBuildFixtureTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp(prefix="fixture_", dir=str(TEST_ROOT)))
        self.documents_dir = self.temp_dir / "documents"
        self.documents_dir.mkdir()
        document_text = (
            "第一章\u3000总则\n"
            "第一条\u3000本规程适用于测试范围。本规程所称试块是指混凝土试块。检测机构应当留存试块。\n"
            "第二条\u3000依照第一条的规定，试块应当标识。\n"
            "第二章\u3000记录\n"
            "第三条\u3000记录应当归档。编号3.5与3.05不同。\n"
            "第四条\u3000本规程适用于试块。试块应当标识。\n"
        )
        document_path = self.documents_dir / "d1.txt"
        document_path.write_text(document_text, encoding="utf-8")
        document_sha = sha256_file(document_path)
        manifest = {
            "documents": [{
                "doc_id": "d1",
                "file": "documents/d1.txt",
                "sha256": document_sha,
                "title": "测试规程",
                "source_url": "https://example.invalid/d1",
            }]
        }
        self.manifest_path = self.temp_dir / "manifest.json"
        write_json(self.manifest_path, manifest)
        records = [
            ("第一条", 1, "d1_ch01", "第一条\u3000本规程适用于测试范围。本规程所称试块是指混凝土试块。检测机构应当留存试块。"),
            ("第二条", 2, "d1_ch01", "第二条\u3000依照第一条的规定，试块应当标识。"),
            ("第三条", 3, "d1_ch02", "第三条\u3000记录应当归档。编号3.5与3.05不同。"),
            ("第四条", 4, "d1_ch02", "第四条\u3000本规程适用于试块。试块应当标识。"),
        ]
        lines = []
        for label, number, chapter_id, text in records:
            lines.append({
                "doc_id": "d1",
                "chapter_id": chapter_id,
                "article_id": f"d1_art{number:03d}",
                "article_number": number,
                "article_label": label,
                "source_url": "https://example.invalid/d1",
                "text": text,
                "text_sha256": sha256_text(text),
            })
        self.articles_path = self.temp_dir / "articles.jsonl"
        self.articles_path.write_text(
            "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in lines), encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _build(self, output_dir):
        assets = load_article_assets(self.articles_path, self.documents_dir, self.manifest_path)
        self.assertEqual(assets["counts"], {"articles": 4, "documents": 1, "chapters": 2})
        extractor = ClauseMetadataExtractor("heuristic", output_dir / "metadata_cache.jsonl", use_cache=False)
        counts = extractor.fill(assets["articles"])
        self.assertEqual(counts["heuristic"], 4)
        texts = [document_embedding_text(item.doc_title, item.article_no, item.text)
                 for item in assets["articles"]]
        vectors = DeterministicFixtureEmbedder().encode_documents(texts)
        vectors_path = output_dir / "vectors.f32"
        vector_stats = write_vectors_f32(vectors, vectors_path)
        links = build_neighbor_links(assets["articles"])
        links += build_reference_links(assets["articles"])
        links += build_term_bridge_links(assets["articles"])
        meta = {
            "schema_version": "ls-v2-1",
            "article_count": "4",
            "vector_dim": "512",
            "bge_model_sha256": "fixture",
            "vectors_f32_sha256": sha256_file(vectors_path),
            "built_at_utc": "2026-11-27T00:00:00Z",
            "metadata_provenance": "heuristic_rules_v1",
            "mobile_model_sha256_status": "missing_model_bytes",
        }
        db_path = output_dir / "ls_corpus.db"
        db_info = build_corpus_database(assets["articles"], links, db_path, meta, CONTRACT_SQL)
        return assets, links, vectors_path, db_path, db_info, vector_stats

    def test_fixture_build_and_verify(self):
        output_dir = self.temp_dir / "out1"
        output_dir.mkdir()
        assets, links, vectors_path, db_path, db_info, vector_stats = self._build(output_dir)
        self.assertEqual(vector_stats["rows"], 4)
        self.assertEqual(vector_stats["bytes"], 4 * 2048)
        self.assertEqual(link_counts(links)["neighbor"], 4)
        self.assertEqual(link_counts(links)["reference"], 1)
        self.assertEqual(link_counts(links)["term_bridge"], 1)
        self.assertIn("第一章", assets["articles"][0].chapter)
        self.assertIn("总则", assets["articles"][0].chapter)
        result = verify_corpus(db_path, vectors_path, expected_articles=4, expected_documents=1,
                               mobile_manifest_path=None)
        self.assertNotEqual(result["status"], "FAILED")
        self.assertEqual(result["counts"]["articles"], 4)
        self.assertEqual(result["counts"]["links"]["neighbor"], 4)
        metadata_checks = [item for item in result["checks"] if item["code"] == "METADATA_LOCAL_LLM"]
        self.assertEqual(metadata_checks[0]["status"], "WARN")
        self.assertIn("heuristic", metadata_checks[0]["detail"])

    def test_verifier_rejects_term_bridge_without_target_scope(self):
        output_dir = self.temp_dir / "bad_link"
        output_dir.mkdir()
        _, _, vectors_path, db_path, _, _ = self._build(output_dir)
        connection = sqlite3.connect(str(db_path))
        try:
            connection.execute(
                "INSERT INTO clause_links(from_id, to_id, link_type, bridge_term, df_count) "
                "VALUES (?,?,?,?,?)", ("d1_art001", "d1_art002", "term_bridge", "试块", 3))
            connection.commit()
        finally:
            connection.close()
        result = verify_corpus(db_path, vectors_path, expected_articles=4, expected_documents=1,
                               mobile_manifest_path=None)
        checks = {item["code"]: item for item in result["checks"]}
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(checks["TERM_BRIDGE_SOURCE_TERM_EXACT"]["status"], "PASS")
        self.assertEqual(checks["TERM_BRIDGE_TARGET_SCOPE_EXACT"]["status"], "FAIL")
        self.assertEqual(checks["TERM_BRIDGE_SAME_DOC_VERSION_BLOCKED"]["status"], "PASS")

    def test_rebuild_is_logically_identical(self):
        first_dir = self.temp_dir / "out1"
        second_dir = self.temp_dir / "out2"
        first_dir.mkdir()
        second_dir.mkdir()
        _, _, vectors_one, db_one, _, _ = self._build(first_dir)
        _, _, vectors_two, db_two, _, _ = self._build(second_dir)
        self.assertEqual(sha256_file(vectors_one), sha256_file(vectors_two))
        self.assertEqual(logical_digest(db_one), logical_digest(db_two))


if __name__ == "__main__":
    unittest.main()