import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pymupdf

from v2_pipeline.manual_library import catalog, sources
from v2_pipeline.manual_library.tests.test_catalog import Encoder
from v2_pipeline.manual_library.verification import check_snapshots


def pdf_fixture(path, *, dense=False, only_text=False):
    with pymupdf.open() as doc:
        first = doc.new_page(width=400, height=600)
        first.insert_text((60, 150), "RUNE")
        if not only_text:
            mark = doc.new_page(width=400, height=600)
            mark.draw_rect((65, 90, 100, 112), color=None, fill=(.1,.1,.1))
            if dense:
                mark.draw_rect((15, 10, 380, 560), color=None, fill=(.1,.1,.1))
        doc.save(path)


class OpticalPageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "manual.pdf"
        self.box = [[126, 176], [203, 176], [203, 228], [126, 228]]

    def test_dense_vectors_and_uncovered_or_uncertain_recognition_are_rejected(self):
        pdf_fixture(self.path, dense=True)
        with patch("rapidocr_onnxruntime.RapidOCR") as engine:
            with self.assertRaisesRegex(ValueError, "第 2 页.*OCR"):
                sources.read_source(self.path)
            engine.assert_not_called()
        sparse = self.root / "sparse.pdf"
        pdf_fixture(sparse)
        for box, score in [(self.box, .41), ([[0,0],[10,0],[10,8],[0,8]], .95)]:
            with patch("rapidocr_onnxruntime.RapidOCR", return_value=Mock(return_value=([[box, "RUNE", score]], None))):
                with self.assertRaisesRegex(ValueError, "第 2 页.*OCR"):
                    sources.read_source(sparse)

    def test_text_only_pdf_does_not_load_optical_engine(self):
        pdf_fixture(self.path, only_text=True)
        with patch.dict("sys.modules", {"rapidocr_onnxruntime": None}):
            self.assertFalse(sources.pdf_uses_optical(self.path))
            self.assertEqual([(p["text"],p["kind"]) for p in sources.read_source(self.path)[1]],
                             [("RUNE", "passage")])

    def test_white_background_separator_preserves_physical_page_numbers(self):
        with pymupdf.open() as doc:
            separator = doc.new_page()
            separator.draw_rect(separator.rect, color=None, fill=(1, 1, 1))
            doc.new_page().insert_text((60, 150), "Original rule.")
            doc.save(self.path)
        self.assertFalse(sources.pdf_uses_optical(self.path))
        _, rows = sources.read_source(self.path, split_pdf_tables=True)
        self.assertEqual([(row["text"], row["page"]) for row in rows], [("Original rule.", 2)])

    def test_repeated_margin_mark_keeps_page_numbers_and_legacy_optical_behavior(self):
        with pymupdf.open() as doc:
            for _ in range(3):
                page = doc.new_page()
                page.draw_circle((297, 41), 13, color=(0, 0, 0))
            doc.new_page().insert_text((60, 150), "Original rule.")
            doc.save(self.path)
        with patch("rapidocr_onnxruntime.RapidOCR") as engine:
            self.assertFalse(sources.pdf_uses_optical(self.path))
            _, rows = sources.read_source(self.path, pdf_outline_layout=sources.PDF_OUTLINE_LAYOUT)
            self.assertEqual([(row["text"], row["page"]) for row in rows], [("Original rule.", 4)])
            engine.assert_not_called()
            engine.return_value.return_value = ([], None)
            with self.assertRaisesRegex(ValueError, "第 1、2、3 页.*OCR"):
                sources.read_source(self.path, pdf_outline_layout=sources.PDF_ARTICLE_REFERENCE_LAYOUT)
            self.assertEqual(engine.return_value.call_count, 3)

    def test_optical_search_has_own_provenance_no_rules_and_separate_audit(self):
        pdf_fixture(self.path)
        weights = self.root / "weights"
        (weights / "onnx").mkdir(parents=True)
        (weights / "onnx/model.onnx").write_bytes(b"mechanism")
        (weights / "tokenizer.json").write_bytes(b"mechanism")
        model = Mock(return_value=([[self.box, "RUNE", .81]], None))
        direct = [{"quote":"RUNE","scope":"", "condition":"", "action":"", "target":"RUNE", "defines":[], "uses":[]}]
        library = self.root / "library"
        with patch("rapidocr_onnxruntime.RapidOCR", return_value=model), \
                patch.object(catalog, "DenseEncoder", Encoder), \
                patch.object(catalog, "extract_rules", return_value=direct) as extract, \
                patch.object(catalog, "optical_profile", return_value="profile-a") as profile, \
                patch.object(check_snapshots, "optical_profile", return_value="profile-a"):
            a = catalog.ingest(library, self.path, "paper", None, "model", weights)
            cat = catalog.Catalog(library, weights)
            self.addCleanup(cat.close)
            results = cat.search("RUNE")
            raw = next(r for r in results if r["kind"] == "passage")
            opt = next(r for r in results if r["kind"] == "optical")
            self.assertEqual(raw["text"], opt["text"])
            self.assertEqual(raw["rules"], direct)
            self.assertEqual(opt["rules"], [])
            self.assertEqual(opt["page"], 2)
            self.assertIn("需核对原页", opt["locator"])
            self.assertEqual(cat.related(opt["article_id"]), [])
            self.assertEqual(self.path.read_bytes(), Path(opt["original_file"]).read_bytes())
            extract.assert_called_once()
            report = check_snapshots.audit(library, reencode=False)["documents"][0]
            self.assertTrue(report["ok"], report)
            self.assertEqual((report["verbatim_rows"], report["optical_reproduced_rows"]), (1, 1))
            self.assertEqual(report["optical_pages"], [2])
            with patch.object(check_snapshots, "optical_profile", return_value="other"):
                mismatch = check_snapshots.audit(library, reencode=False)["documents"][0]
                self.assertIn("ocr_runtime_fingerprint", mismatch["failure_counts"])
            self.assertTrue(catalog.ingest(library, self.path, "paper", None, "model", weights)["reused"])
            profile.return_value = "profile-b"
            b = catalog.ingest(library, self.path, "paper", None, "model", weights)
            self.assertNotEqual(a["snapshot_id"], b["snapshot_id"])
            self.assertEqual(a["source_sha256"], b["source_sha256"])


if __name__ == "__main__":
    unittest.main()
