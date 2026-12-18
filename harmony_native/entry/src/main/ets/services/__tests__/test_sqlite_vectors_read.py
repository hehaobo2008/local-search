"""真实语料库读取校验：只读 ls_corpus.db + vectors.f32（1008 条），核对元信息/rowid 连续性/向量范数/
vectors_f32_sha256/模型 SHA-256，并用冻结词流验证参数化 FTS5 MATCH 的精确命中。"""
import hashlib
import json
import os
import sqlite3
import struct
import unittest

import common_paths
import token_flow_ref as ref

EXPECTED_ARTICLES = 1008
EXPECTED_DOCS = 20
VECTOR_DIM = 512
ROW_BYTES = VECTOR_DIM * 4

FTS_TERMS = ["第16条", "3.5", "3.05", "3.5.2", "1.5"]


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


@unittest.skipUnless(os.path.isfile(common_paths.DB_PATH) and os.path.isfile(common_paths.VECTORS_PATH),
                     "real corpus artifacts not available")
class RealCorpusReadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = sqlite3.connect(f"file:{common_paths.DB_PATH}?mode=ro", uri=True)
        cls.conn.row_factory = sqlite3.Row

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def test_meta_and_contiguity(self):
        meta = {row["key"]: row["value"] for row in self.conn.execute("SELECT key, value FROM corpus_meta")}
        self.assertEqual(meta["schema_version"], "ls-v2-1")
        self.assertEqual(meta["vector_dim"], str(VECTOR_DIM))
        self.assertEqual(meta["article_count"], str(EXPECTED_ARTICLES))
        row = self.conn.execute("SELECT COUNT(*) n, MIN(rowid) lo, MAX(rowid) hi FROM clauses").fetchone()
        self.assertEqual((row["n"], row["lo"], row["hi"]), (EXPECTED_ARTICLES, 1, EXPECTED_ARTICLES))
        docs = self.conn.execute("SELECT COUNT(DISTINCT doc_id) FROM clauses").fetchone()[0]
        self.assertEqual(docs, EXPECTED_DOCS)
        fts = self.conn.execute("SELECT COUNT(*) FROM clauses_fts").fetchone()[0]
        self.assertEqual(fts, EXPECTED_ARTICLES)

    def test_vectors_sidecar(self):
        size = os.path.getsize(common_paths.VECTORS_PATH)
        self.assertEqual(size, EXPECTED_ARTICLES * ROW_BYTES)
        with open(common_paths.VECTORS_PATH, "rb") as handle:
            raw = handle.read()
        max_deviation = 0.0
        for rowid in range(EXPECTED_ARTICLES):
            base = rowid * ROW_BYTES
            values = struct.unpack_from("<" + "f" * VECTOR_DIM, raw, base)
            squares = 0.0
            for value in values:
                self.assertTrue(value == value and abs(value) != float("inf"), "nonfinite")
                squares += value * value
            deviation = abs((squares ** 0.5) - 1.0)
            if deviation > max_deviation:
                max_deviation = deviation
        self.assertLessEqual(max_deviation, 0.001)
        meta = {row["key"]: row["value"] for row in self.conn.execute("SELECT key, value FROM corpus_meta")}
        self.assertEqual(_sha256_file(common_paths.VECTORS_PATH), meta["vectors_f32_sha256"])
        os.makedirs(common_paths.FIXTURE_DIR, exist_ok=True)
        with open(os.path.join(common_paths.FIXTURE_DIR, "vectors_check.json"), "w", encoding="utf-8") as handle:
            json.dump({"article_count": EXPECTED_ARTICLES, "vector_dim": VECTOR_DIM,
                       "max_norm_deviation": max_deviation, "tolerance": 0.001}, handle, indent=2)

    def test_parameterized_fts_match_exactness(self):
        token_sets = {}
        for row in self.conn.execute("SELECT rowid, text FROM clauses ORDER BY rowid"):
            token_sets[row["rowid"]] = ref.tokenize_to_fts_column(row["text"]).split(" ")
        fts_cases = {}
        for term in FTS_TERMS:
            expected = [rowid for rowid, tokens in token_sets.items() if term in tokens]
            expression = ref.build_match_expression([term])
            actual = [row[0] for row in self.conn.execute(
                "SELECT rowid FROM clauses_fts WHERE tokens MATCH ? ORDER BY rowid", (expression,))]
            self.assertEqual(actual, expected, term)
            fts_cases[term] = actual
        os.makedirs(common_paths.FIXTURE_DIR, exist_ok=True)
        with open(os.path.join(common_paths.FIXTURE_DIR, "fts_cases.json"), "w", encoding="utf-8") as handle:
            json.dump(fts_cases, handle, ensure_ascii=False, indent=2)

    def test_device_model_sha256_matches_meta(self):
        meta = {row["key"]: row["value"] for row in self.conn.execute("SELECT key, value FROM corpus_meta")}
        if not os.path.isfile(common_paths.MODEL_PATH):
            self.skipTest("device BGE model not present at local path")
        actual = _sha256_file(common_paths.MODEL_PATH)
        self.assertEqual(actual, meta["bge_model_sha256"])


if __name__ == "__main__":
    unittest.main()