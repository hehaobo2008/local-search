import hashlib
import os
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pymupdf

from v2_pipeline.manual_library import desktop, pdf_reader


class DesktopOriginalTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "original.pdf"
        with pymupdf.open() as doc:
            for i, color in enumerate([(1, 0, 0), (0, 1, 0), (0, 0, 1)], 1):
                page = doc.new_page(width=300, height=300)
                page.draw_rect(page.rect, fill=color, width=0)
                page.insert_text((40, 80), f"Physical page {i} unique citation")
            doc.save(self.path)
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.row = {"article_id": "case:version:p3", "doc_title": "测试手册", "original_file": str(self.path),
                    "source_sha256": digest, "version_id": digest, "page": 2, "pages": [2, 3], "locator": "第2–3页"}
        self.item = {**self.row, "snippet": "Physical page 3 unique citation"}
        self.window = desktop._Window.__new__(desktop._Window)
        self.window.root, self.window.busy = self.root, False
        self.window.status = tk.StringVar(self.root)
        self.window.evidence = Mock()
        self.window.evidence.selection.return_value = ("selected",)
        self.window.items = {"selected": self.item}
        self.window._catalog = Mock()
        self.window._catalog.return_value.get.return_value = self.row

        def run(_message, work, finish):
            try:
                value = work()
            except Exception as exc:
                self.window.status.set(str(exc))
                return
            finish(value)
        self.window._start = run
        self.addCleanup(delattr, self.window, "_start")

    def test_open_cited_page_render_zoom_navigate_and_return(self):
        opened = []
        reader_class = pdf_reader.PdfReader

        def capture(*args):
            opened.append(reader_class(*args))
            return opened[-1]

        with patch.object(pdf_reader, "PdfReader", side_effect=capture):
            self.window._open()
        reader, = opened
        self.assertEqual(reader.page_number, 3)
        self.assertEqual(reader.photo.get(12, 12), (0, 0, 255))
        page = reader.doc[2]
        self.assertEqual(page.first_annot.type[1], "Highlight")
        with pymupdf.open(self.path) as original:
            self.assertIsNone(original[2].first_annot)
        self.assertIn("第 3 页", self.window.status.get())
        initial_width = reader.photo.width()
        reader.zoom(1.25)
        self.assertGreater(reader.photo.width(), initial_width)
        reader.previous.invoke()
        self.assertEqual(reader.page_number, 2)
        self.assertEqual(reader.photo.get(12, 12), (0, 255, 0))
        reader.following.invoke()
        self.assertEqual(reader.page_number, 3)
        reader_button = next(w for bar in reader.window.winfo_children() for w in bar.winfo_children()
                             if w.winfo_class() == "TButton" and w.cget("text") == "用系统阅读器打开")
        launcher = "os.startfile" if os.name == "nt" else "subprocess.Popen"
        with patch(launcher) as external:
            reader_button.invoke()
            external.assert_called_once()
            self.path.write_bytes(b"changed while reader is open")
            reader_button.invoke()
            external.assert_called_once()
        self.assertIn("指纹不一致", reader.status.get())
        reader.previous.invoke()
        self.assertEqual(reader.photo.get(12, 12), (0, 255, 0))
        reader.window.destroy()
        self.assertTrue(reader.doc.is_closed)
        self.assertTrue(self.root.winfo_exists())

    def test_edited_or_damaged_pdf_is_refused(self):
        # An edited but still-openable PDF and an unreadable replacement must
        # both fail the saved snapshot hash before a reader is constructed.
        original = self.path.read_bytes()
        for data in (original + b"\n% newer edition", b"not a PDF"):
            self.path.write_bytes(data)
            with patch.object(pdf_reader, "PdfReader") as reader:
                self.window._open()
                reader.assert_not_called()
            self.assertIn("指纹不一致", self.window.status.get())
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.row["version_id"] = self.row["source_sha256"] = self.item["version_id"] = digest
        self.window._open()
        self.assertIn("PDF 无法打开", self.window.status.get())
        self.assertFalse(self.root.winfo_children())

    def test_wrong_page_rejected_and_non_pdf_keeps_system_reader(self):
        self.row["page"] = 9
        self.window._open()
        self.assertIn("页码超出", self.window.status.get())
        for extension in (".docx", ".txt", ".md"):
            self.row["original_file"] = str(self.path.with_suffix(extension))
            with patch("v2_pipeline.manual_library.__main__._open_original") as opener:
                self.window._open()
                opener.assert_called_once_with(self.row)


class CitationLocationTest(unittest.TestCase):
    def test_end_of_line_on_old_page_can_be_located_by_its_printed_context(self):
        with pymupdf.open() as doc:
            old = doc.new_page()
            old.insert_text((40, 50), "X marks a label.")
            old.insert_text((40, 110), "Earlier instructions. X")
            doc.new_page().insert_text((40, 85), "is the new target on the next page.")
            quote = "X\nis the new target on the next page."
            row = {"page": 1, "pages": [1, 2], "text": "Earlier instructions. " + quote}
            page, highlights = pdf_reader._citation_highlights(doc, row, quote)
            self.assertEqual(page, 1)
            self.assertEqual(list(highlights), [1, 2])
            self.assertGreater(highlights[1][0].x0, 110)
            self.assertGreater(highlights[1][0].y0, 90)

    def test_discontinuous_quote_matches_the_unique_printed_heading_line(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((280, 80), "Accuracy")
            page.insert_text((40, 95), "An unrelated column.")
            page.insert_text((280, 110), "This range determines Accuracy.")
            quote = "Accuracy\nThis range determines Accuracy."
            row = {"page": 1, "pages": [1], "text": quote}
            first, highlights = pdf_reader._citation_highlights(doc, row, quote)
            self.assertEqual(first, 1)
            heading, body = highlights[1]
            self.assertGreater(min(heading.x0, body.x0), 270)
            self.assertLess(heading.y0, body.y0)

    def test_cross_page_citation_highlights_both_original_pages(self):
        lead = "First part of the original sentence"
        tail = "continues on the next page."
        with pymupdf.open() as doc:
            doc.new_page().insert_text((40, 80), lead)
            doc.new_page().insert_text((40, 110), tail)
            quote = f"{lead}\n{tail}"
            row = {"page": 1, "pages": [1, 2], "text": quote}
            page, highlights = pdf_reader._citation_highlights(doc, row, quote)
            self.assertEqual(page, 1)
            self.assertEqual(list(highlights), [1, 2])
            self.assertLess(highlights[1][0].y0, highlights[2][0].y0)
            wrong_order = f"{tail}\n{lead}"
            row["text"] = wrong_order
            self.assertEqual(pdf_reader._citation_highlights(doc, row, wrong_order)[1], {})

    def test_cross_page_citation_prefers_the_original_whole_line_to_a_repeated_fragment(self):
        lead = "Send the full record to"
        middle = "supervised dispatch and"
        tail = "retain the decision."
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((45, 140), lead)
            page.insert_text((45, 158), middle)
            page = doc.new_page()
            page.insert_text((45, 60), tail)
            page.insert_text((45, 100), "Inform supervised dispatch and the records officer.")
            quote = f"{lead}\n{middle}\n{tail}"
            row = {"page": 1, "pages": [1, 2], "text": quote}
            first, highlights = pdf_reader._citation_highlights(doc, row, quote)
            self.assertEqual(first, 1)
            self.assertEqual({n: len(bounds) for n, bounds in highlights.items()}, {1: 2, 2: 1})
            page.insert_text((45, 130), middle)
            self.assertEqual(pdf_reader._citation_highlights(doc, row, quote)[1], {})


if __name__ == "__main__":
    unittest.main()
