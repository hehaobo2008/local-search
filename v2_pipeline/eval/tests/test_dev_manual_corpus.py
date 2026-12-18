"""Pure synthetic tests for the manual corpus loader."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from v2_pipeline.eval import dev_manual_corpus as manual


class FakeEncoder:
    model_sha256 = "a" * 64
    tokenizer_sha256 = "b" * 64

    def __init__(self, model_dir):
        self.model_dir = model_dir

    def encode(self, texts, is_query=False, batch_size=8):
        return np.asarray([[float(len(text)), 1.0] for text in texts], dtype=np.float32)


class FakeRetriever:
    def __init__(self, bundle, bge_model_dir=None):
        self.bundle = bundle
        self.bge_model_dir = bge_model_dir


def _load(path: Path):
    with patch.object(manual, "DenseEncoder", FakeEncoder), patch.object(manual, "DbRetriever", FakeRetriever):
        return manual.load_manual_retriever(path)


class ManualCorpusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_utf8_bom_markdown_metadata_and_verbatim_text(self):
        content = "# 标题\n\n第一段第一行\n第一段第二行\n\n第二段尾文字"
        raw = b"\xef\xbb\xbf" + content.encode("utf-8")
        path = Path(self.tmp.name) / "handbook.md"
        path.write_bytes(raw)
        retriever = _load(path)
        bundle = retriever.bundle
        clauses = bundle.clauses
        self.assertEqual(bundle.identity["file_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(bundle.identity["article_count"], len(clauses))
        self.assertEqual(bundle.identity["doc_title"], "handbook.md")
        self.assertEqual(bundle.vectors.shape[0], len(clauses))
        self.assertFalse(clauses[0]["text"].startswith("\ufeff"))
        self.assertTrue(all(clause["text"] in content for clause in clauses))
        self.assertEqual(clauses[0]["chapter"], "标题")
        self.assertEqual(clauses[-1]["text"], "第二段尾文字")
        self.assertEqual(clauses[-1]["line_start"], 6)
        self.assertEqual(clauses[-1]["line_end"], 6)
        for clause in clauses:
            self.assertEqual(clause["pdf_page_start"], -1)
            self.assertTrue(clause["article_id"].startswith(clause["doc_id"] + ":p"))
            self.assertEqual(clause["paragraph_id"], clause["article_id"])
        second = _load(path).bundle.clauses
        self.assertEqual([row["article_id"] for row in clauses], [row["article_id"] for row in second])

    def test_txt_utf8_bom_and_blank_lines(self):
        content = "\ufeff第一段\n\n第二段"
        path = Path(self.tmp.name) / "handbook.txt"
        path.write_bytes(content.encode("utf-8"))
        clauses = _load(path).bundle.clauses
        self.assertEqual([clause["text"] for clause in clauses], ["第一段", "第二段"])
        self.assertFalse(clauses[0]["text"].startswith("\ufeff"))

    def test_long_line_is_chunked_without_losing_tail(self):
        content = "甲" * 1000
        path = Path(self.tmp.name) / "long.txt"
        path.write_text(content, encoding="utf-8")
        clauses = _load(path).bundle.clauses
        self.assertGreaterEqual(len(clauses), 3)
        self.assertTrue(all(len(clause["text"]) <= manual.MAX_CHUNK_CHARS for clause in clauses))
        self.assertEqual("".join(clause["text"] for clause in clauses), content)
        self.assertEqual(clauses[-1]["line_start"], 1)
        self.assertEqual(clauses[-1]["line_end"], 1)

    def test_missing_format_empty_and_oversize_errors(self):
        with self.assertRaises(manual.ManualCorpusError):
            _load(Path(self.tmp.name) / "missing.md")
        pdf = Path(self.tmp.name) / "handbook.pdf"
        pdf.write_text("x", encoding="utf-8")
        with self.assertRaises(manual.ManualCorpusError):
            _load(pdf)
        empty = Path(self.tmp.name) / "empty.txt"
        empty.write_text(" \n\n", encoding="utf-8")
        with self.assertRaises(manual.ManualCorpusError):
            _load(empty)
        oversize = Path(self.tmp.name) / "oversize.txt"
        oversize.write_text("0123456789", encoding="utf-8")
        with patch.object(manual, "MAX_FILE_BYTES", 9):
            with self.assertRaises(manual.ManualCorpusError):
                _load(oversize)


if __name__ == "__main__":
    unittest.main()