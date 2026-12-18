"""Regression for independently flowing PDF columns and stable source replay."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import pymupdf

from v2_pipeline.manual_library.pdf_reader import _citation_highlights
from v2_pipeline.manual_library.pdf_tables import _grid_rows
from v2_pipeline.manual_library.sources import PDF_OUTLINE_LAYOUT, read_source


def pdf(path, lines):
    with pymupdf.open() as document:
        page = document.new_page(width=620, height=700)
        for x, y, value in lines:
            page.insert_text((x, y), value, fontsize=10)
        document.save(path)


class PdfLayoutTests(unittest.TestCase):
    def test_long_table_row_can_use_an_exact_physical_cell_reordering(self):
        header = [(0, 0, 50, 20), (50, 0, 160, 20)]
        body = [(0, 20, 50, 65), (50, 20, 160, 65)]
        grid = SimpleNamespace(rows=[SimpleNamespace(cells=header), SimpleNamespace(cells=body)],
                               bbox=(0, 0, 160, 65), col_count=2,
                               extract=lambda: [["类型", "示例"], ["器件", "甲 乙 丙 丁 戊 己 、 、 、 、 、"]])
        self.assertEqual(_grid_rows(grid, [], 24), [])
        exact = {body[0]: "器件", body[1]: "甲、乙、丙、丁、戊、己"}
        rows, columns, _ = _grid_rows(grid, [], 24, read_cell=exact.__getitem__)
        self.assertEqual(columns, ["类型", "示例"])
        self.assertEqual(rows[1][:2], ("| 器件 | 甲、乙、丙、丁、戊、己 |", list(exact.values())))
        exact[body[1]] = "甲、乙、丙、丁、戊、庚"
        self.assertEqual(_grid_rows(grid, [], 24, read_cell=exact.__getitem__), [])

    def test_full_width_page_markers_leave_original_page_joins_intact(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "full-width-page-markers.pdf"
            with pymupdf.open() as document:
                for number, text in enumerate(("第一句跨", "页写完。"), 1):
                    page = document.new_page(width=600, height=720)
                    page.insert_text((48, 155), text, fontname="china-s")
                    page.insert_text((48, 630), f"－{number}－", fontname="china-s")
                    page.insert_text((300, 655), "Printed for distribution")
                    page.insert_text((300, 681), "Local operations manual")
                document.save(path)
            old_digest, old_rows = read_source(path, pdf_outline_layout=7)
            digest, rows = read_source(path, pdf_outline_layout=PDF_OUTLINE_LAYOUT)
        self.assertEqual(old_digest, digest)
        self.assertTrue(any(r["kind"] == "passage" and "－1－" in "".join(r["text"].split()) for r in old_rows))
        footers = [r["text"].strip() for r in rows if r["kind"] == "page_footer" and "－" in r["text"]]
        self.assertEqual(["".join(t.split()) for t in footers], ["－1－", "－2－"])
        body, = [r for r in rows if r["kind"] == "passage"]
        self.assertEqual(("".join(body["text"].split()), body["pages"]), ("第一句跨页写完。", [1, 2]))

    def test_page_number_above_footer_lines_does_not_break_cross_page_body(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "printed-folios.pdf"
            with pymupdf.open() as document:
                for number, text in enumerate(("The first sentence continues", "on the next page."), 1):
                    page = document.new_page(width=600, height=720)
                    page.insert_text((48, 160), text)
                    if number == 2:
                        page.insert_text((48, 225), "- 2 -")
                    page.insert_text((48, 628), f"- {number} -")
                    page.insert_text((300, 650), "Printed for distribution")
                    page.insert_text((300, 674), "Local operations manual")
                document.save(path)
            old_digest, old_rows = read_source(path, pdf_outline_layout=6)
            digest, rows = read_source(path, pdf_outline_layout=PDF_OUTLINE_LAYOUT)
        self.assertEqual(old_digest, digest)
        self.assertTrue(any(r["kind"] == "passage" and "- 1 -" in r["text"] for r in old_rows))
        self.assertEqual([r["text"] for r in rows if r["kind"] == "page_footer" and r["text"].startswith("-")],
                         ["- 1 -", "- 2 -"])
        main, number = [r for r in rows if r["kind"] == "passage"]
        self.assertEqual((main["text"], main["pages"]), ("The first sentence continues\non the next page.", [1, 2]))
        self.assertEqual((number["text"], number["pages"]), ("- 2 -", [2]))

    def test_repeated_high_folios_on_alternating_margins_are_excluded_from_body(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "alternating-folios.pdf"
            with pymupdf.open() as document:
                for number, body in enumerate(("The operative sentence crosses", "the first page.", "Keep the log."), 1):
                    page = document.new_page(width=600, height=720)
                    page.insert_text((48, 185), body)
                    if number == 2:
                        page.insert_text((48, 550), "- 2 -")
                    marker = f"- {number} -"
                    x = 50 if number % 2 else 550 - pymupdf.get_text_length(marker, fontsize=11)
                    page.insert_text((x, 592), marker)
                    page.insert_text((330, 666), "Printed operations manual")
                document.save(path)
            legacy_digest, legacy = read_source(path, pdf_outline_layout=8)
            digest, rows = read_source(path, pdf_outline_layout=PDF_OUTLINE_LAYOUT)
        self.assertEqual(legacy_digest, digest)
        self.assertTrue(any(row["kind"] == "passage" and "- 1 -" in row["text"] for row in legacy))
        self.assertEqual([r["text"] for r in rows if r["kind"] == "page_footer" and r["text"].startswith("-")],
                         ["- 1 -", "- 2 -", "- 3 -"])
        body = [r for r in rows if r["kind"] == "passage"]
        self.assertEqual((body[0]["text"], body[0]["pages"]), ("The operative sentence crosses\nthe first page.", [1, 2]))
        self.assertEqual(sum(r["text"].count("- 2 -") for r in body), 1)

    def test_centered_chapter_title_joins_the_aligned_original_boxes_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chapter-title.pdf"
            with pymupdf.open() as document:
                page = document.new_page(width=600, height=720)
                for x, y, label in [(236, 260, "第一章"), (300, 260, "总"), (348, 260, "则"),
                                    (120, 310, "第一条 设备应当登记。"), (44, 400, "第二章"),
                                    (395, 400, "另一栏说明")]:
                    page.insert_text((x, y), label, fontsize=16, fontname="china-s")
                document.save(path)
            old_hash, old = read_source(path, pdf_outline_layout=9)
            actual_hash, rows = read_source(path, pdf_outline_layout=PDF_OUTLINE_LAYOUT)
        self.assertEqual(old_hash, actual_hash)
        self.assertIn("第一章", [r["text"] for r in old])
        self.assertIn("第一章总则", [r["text"] for r in rows if r["kind"] == "heading"])
        actual = next(r for r in rows if "设备应当登记" in r["text"])
        self.assertEqual(actual["chapter"], "第一章总则")
        self.assertNotIn("第二章另一栏说明", [r["text"] for r in rows])
        self.assertTrue(any("另一栏说明" in r["text"] for r in rows))

    def test_decimal_at_a_wrapped_line_keeps_its_article_without_hiding_numbered_headings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "numeric-wrap.pdf"
            with pymupdf.open() as document:
                page = document.new_page(width=600, height=720)
                lines = [(160, "第一条 校准后允许的偏差为"), (184, "3.5 毫米"),
                         (208, "超过该值时重新校准。"), (280, "3.5 检查记录")]
                for y, text in lines:
                    page.insert_text((92, y), text, fontsize=16, fontname="china-s")
                document.save(path)
            old_hash, old = read_source(path, pdf_outline_layout=10)
            new_hash, rows = read_source(path, pdf_outline_layout=PDF_OUTLINE_LAYOUT)
        self.assertEqual(old_hash, new_hash)
        self.assertTrue(any(r["kind"] == "heading" and r["text"] == "3.5 毫米" for r in old))
        (rule,) = [r for r in rows if r["article_no"] == "第一条"]
        self.assertEqual(rule["kind"], "passage")
        self.assertIn("偏差为\n3.5 毫米\n超过该值时", rule["text"])
        self.assertEqual((rule["page"], rule["line_start"], rule["line_end"]), (1, 1, 3))
        self.assertIn("3.5 检查记录", [r["text"] for r in rows if r["kind"] == "heading"])

    def test_aligned_rule_number_is_not_mistaken_for_a_heading_or_attached_to_previous_rule(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "coded-regulations.pdf"
            with pymupdf.open() as document:
                page = document.new_page()
                page.insert_text((42, 150), "3 a + + ) The container must be closed.", fontsize=10)
                page.insert_text((52, 174), "B12c)", fontsize=10)
                page.insert_text((104, 174), "An inspector must sign the return form.", fontsize=10)
                page.insert_text((104, 185), "Keep the duplicate at the desk.", fontsize=10)
                document.save(path)
            digest, rows = read_source(path, pdf_outline_layout=5)
            old_digest, previous = read_source(path, pdf_outline_layout=4)
        self.assertEqual(digest, old_digest)
        self.assertNotEqual(previous, rows)
        self.assertEqual([r["article_no"] for r in rows], ["3a++", "B12c", "B12c"])
        self.assertTrue(all(r["kind"] == "passage" for r in rows))
        self.assertEqual(rows[1]["text"], "B12c)An inspector must sign the return form.")
        self.assertEqual(rows[2]["text"], "Keep the duplicate at the desk.")

    def test_small_keycap_follows_its_printed_position_without_breaking_the_menu_name(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "shortcut.pdf"
            with pymupdf.open() as document:
                page = document.new_page(width=460, height=600)
                start = "board layout menu"
                left = " or press"
                left_x = 50 + pymupdf.get_text_length(start, fontsize=10) + 14
                key_x = left_x + pymupdf.get_text_length(left, fontsize=10) + 3
                tail_x = key_x + pymupdf.get_text_length("F8", fontsize=7) + 4
                page.insert_text((50, 150), "Choose the Update", fontsize=10)
                page.insert_text((key_x, 164), "F8", fontsize=7)
                page.insert_text((50, 166), start, fontsize=10)
                page.insert_text((left_x, 166), left, fontsize=10)
                page.insert_text((tail_x, 166), "to copy the design.", fontsize=10)
                page.insert_text((320, 245), "F2", fontsize=7)
                document.save(path)
            previous = read_source(path, pdf_outline_layout=3)
            current = read_source(path, pdf_outline_layout=4)
        self.assertEqual(previous[0], current[0])
        text = "\n".join(r["text"] for r in current[1])
        self.assertIn("Choose the Update\nboard layout menu or press F8 to copy the design.", text)
        self.assertEqual(text.count("F8"), 1)
        self.assertIn("F2", text)
        self.assertNotEqual(previous[1], current[1])

    def test_repeated_print_layout_recovers_distinct_section_titles_without_bookmarks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "printed-handbook.pdf"
            with pymupdf.open() as document:
                for title in ("Setting the clock", "Maintenance schedule", "Verifying the indicator", ""):
                    page = document.new_page(width=560, height=720)
                    page.insert_text((45, 65), "Running manual heading", fontname="hebo", fontsize=15)
                    if title:
                        page.insert_text((45, 109), title, fontname="hebo", fontsize=15)
                    for i in range(3 if title == "Verifying the indicator" else 6):
                        page.insert_text((45, 170 + 18*i), f"Read the complete instruction before operation {i}.")
                    page.insert_text((45, 310), "Apply the adjustment.", fontname="hebo", fontsize=16)
                document.save(path)
            digest, current = read_source(path, pdf_outline_layout=3)
            old_digest, old = read_source(path, pdf_outline_layout=2)
        self.assertEqual(digest, old_digest)
        self.assertEqual([x["text"] for x in current if x["kind"] == "heading"],
                         ["Setting the clock", "Maintenance schedule", "Verifying the indicator"])
        self.assertFalse(any(x["kind"] == "heading" for x in old))
        body = next(x for x in current if x["page"] == 4 and "complete instruction" in x["text"])
        self.assertEqual(body["chapter"], "Verifying the indicator")

    def test_outline_uses_only_unique_titles_on_the_declared_page(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "outlined-handbook.pdf"
            with pymupdf.open() as document:
                for lines in (
                        ["Handbook", "3.Operations", "3.1 Gate setting", "Use the marked gate."],
                        ["3.Operations", "Reference", "Reference", "Keep this text searchable."]):
                    page = document.new_page()
                    for i, text in enumerate(lines):
                        page.insert_text((50, 145 + i * 22), text, fontsize=11)
                document.set_toc([[1, "Handbook", 1], [2, "3. Operations", 1], [2, "Reference", 2]])
                document.save(path)
            sha, parts = read_source(path, pdf_outline_layout=1)
            old_sha, previous = read_source(path)
        self.assertEqual(sha, old_sha)
        self.assertFalse(any(row["kind"] == "heading" and "3.Operations" in row["text"] for row in previous))
        guide = next(row for row in parts if "marked gate" in row["text"])
        self.assertEqual(guide["chapter"], "Handbook / 3.Operations / 3.1 Gate setting")
        self.assertEqual([(row["page"], row["text"]) for row in parts if row["kind"] == "heading"],
                         [(1, "Handbook"), (1, "3.Operations"), (1, "3.1 Gate setting")])

    def test_numbered_answer_inherits_its_question_and_contents_is_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "faq.pdf"
            with pymupdf.open() as document:
                for lines in (
                        ["4.Main questions..................2", "Other text.........2"],
                        ["Handbook", "4.Main questions", "4.1 Where is the valve?", "A: On the inner frame.",
                         "4.2 When is it checked?", "Answer: Before startup."]):
                    page = document.new_page()
                    for i, text in enumerate(lines):
                        page.insert_text((40, 145 + i * 18), text, fontsize=11)
                document.set_toc([[1, "Handbook", 2], [2, "4.Main questions", 2]])
                document.save(path)
            _, old = read_source(path, pdf_outline_layout=1)
            _, current = read_source(path, pdf_outline_layout=2)
        contents = [r for r in current if r["kind"] == "contents"]
        self.assertEqual([(r["page"], r["text"]) for r in contents], [(1, "4.Main questions..................2")])
        self.assertFalse(any(r["kind"] == "contents" for r in old))
        self.assertTrue(any(r["kind"] == "passage" and "Other text" in r["text"] for r in current))
        answers = [r for r in current if r["text"].startswith(("A:", "Answer:"))]
        self.assertEqual([r["chapter"] for r in answers],
                         ["Handbook / 4.Main questions / 4.1 Where is the valve?",
                          "Handbook / 4.Main questions / 4.2 When is it checked?"])

    def test_ruled_table_keeps_vertical_merge_and_original_page(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rubric.pdf"
            with pymupdf.open() as document:
                document.new_page()
                page = document.new_page()
                for y in (150, 180, 210, 240):
                    page.draw_line((136 if y == 210 else 40, y), (295, y))
                for x in (40, 136, 240, 295):
                    page.draw_line((x, 150), (x, 240))
                for x, y, value in (
                    (46, 169, "Category"), (146, 169, "Action"), (248, 169, "Points"),
                    (46, 202, "Policy"), (146, 199, "Present"), (248, 199, "5"),
                    (146, 229, "Absent"), (248, 229, "0"),
                ):
                    page.insert_text((x, y), value, fontsize=10)
                document.save(path)
            sha, rows = read_source(path, split_pdf_tables=True)
            self.assertEqual((sha, rows), read_source(path, split_pdf_tables=True))
            old_sha, old = read_source(path)
        self.assertEqual(sha, old_sha)
        self.assertFalse(any(row["kind"].startswith("table_") for row in old))
        self.assertEqual([r["kind"] for r in rows], ["table_header", "table_row", "table_row"])
        self.assertEqual({r["table"]["id"] for r in rows}, {"pdf:2:1"})
        self.assertEqual(rows[1]["table"]["cells"], ["Policy", "Present", "5"])
        self.assertEqual(rows[2]["table"]["cells"], ["Policy", "Absent", "0"])
        self.assertTrue(all(r["page"] == 2 and r["locator"].startswith("第2页") for r in rows))

    def test_ordinary_ruled_grid_keeps_the_physical_decimal_and_row_location(self):
        from v2_pipeline.manual_library.pdf_reader import _citation_highlights

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "printed-grid.pdf"
            with pymupdf.open() as document:
                page = document.new_page()
                for y in (150, 180, 210, 240):
                    page.draw_line((40, y), (310, y))
                for x in (40, 140, 225, 310):
                    page.draw_line((x, 150), (x, 240))
                for x, y, value in (
                    (50, 169, "Mode"), (148, 169, "Small"), (235, 169, "Large"),
                    (50, 198, "Basic"), (148, 198, "12"), (235, 198, "17"),
                    (50, 229, "Extended"), (148, 229, "7"), (156.34, 229, "5"), (235, 229, "9"),
                    (153.56, 229, "."),
                ):
                    page.insert_text((x, y), value, fontsize=10)
                document.save(path)

            _, earlier = read_source(path, split_pdf_tables=True, pdf_table_layout=5)
            _, current = read_source(path, split_pdf_tables=True)
            old_row = next(row for row in earlier if "Extended" in row["text"])
            row = next(row for row in current if "Extended" in row["text"])
            self.assertNotEqual(old_row["table"]["cells"][1], "7.5")
            self.assertEqual(row["table"]["cells"], ["Extended", "7.5", "9"])
            with pymupdf.open(path) as original:
                page_no, bounds = _citation_highlights(original, row, row["text"])
                self.assertEqual(page_no, 1)
                self.assertEqual(bounds[1], (pymupdf.Rect(40, 210, 310, 240),))

    def test_ruled_table_preserves_blank_first_header_and_column_assignments(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "feature-matrix.pdf"
            with pymupdf.open() as document:
                page = document.new_page()
                for y in (150, 180, 210, 240):
                    page.draw_line((40, y), (295, y))
                for x in (40, 136, 240, 295):
                    page.draw_line((x, 150), (x, 240))
                for x, y, value in (
                    (146, 169, "Alpha"), (248, 169, "Beta"),
                    (46, 199, "Pivot"), (146, 199, "Yes"), (248, 199, "N/A"),
                    (46, 229, "Mirror"), (146, 229, "N/A"), (248, 229, "Yes"),
                ):
                    page.insert_text((x, y), value, fontsize=10)
                document.save(path)
            _, old = read_source(path, split_pdf_tables=True, pdf_table_layout=1)
            _, rows = read_source(path, split_pdf_tables=True)
        self.assertFalse(any(row["kind"].startswith("table_") for row in old))
        self.assertEqual([row["kind"] for row in rows], ["table_header", "table_row", "table_row"])
        self.assertEqual(rows[0]["table"]["columns"], ["", "Alpha", "Beta"])
        self.assertEqual(rows[1]["table"]["cells"], ["Pivot", "Yes", "N/A"])
        self.assertEqual(rows[2]["table"]["cells"], ["Mirror", "N/A", "Yes"])

    def test_ruled_table_keeps_cells_when_font_bounds_extend_above_the_grid(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "overhang.pdf"
            with pymupdf.open() as document:
                page = document.new_page()
                for y in (150, 180, 210, 240):
                    page.draw_line((40, y), (310, y))
                for x in (40, 140, 225, 310):
                    page.draw_line((x, 150), (x, 240))
                for x, y, value in (
                    (50, 157, "Mode"), (148, 157, "Small"), (235, 157, "Large"),
                    (50, 198, "Basic"), (148, 198, "12"), (235, 198, "17"),
                    (50, 229, "Extended"), (148, 229, "7"), (156.34, 229, "5"), (235, 229, "9"),
                    (153.56, 229, "."),
                    (50, 246, "Numbers are approximate."),
                ):
                    page.insert_text((x, y), value, fontsize=10)
                document.save(path)
            _, previous = read_source(path, split_pdf_tables=True, pdf_table_layout=2)
            _, current = read_source(path, split_pdf_tables=True)
        self.assertFalse(any(row["kind"].startswith("table_") for row in previous))
        table = [row for row in current if row["kind"].startswith("table_")]
        self.assertEqual([row["kind"] for row in table], ["table_header", "table_row", "table_row"])
        self.assertEqual(table[0]["table"]["columns"], ["Mode", "Small", "Large"])
        self.assertEqual(table[1]["table"]["cells"], ["Basic", "12", "17"])
        self.assertEqual(table[2]["table"]["cells"], ["Extended", "7.5", "9"])
        self.assertTrue(any("Numbers are approximate." in row["text"] for row in current if row["kind"] == "passage"))

    def test_header_split_by_vertical_rule_stays_searchable_as_plain_text(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ambiguous.pdf"
            with pymupdf.open() as document:
                page = document.new_page()
                for y in (150, 180, 210):
                    page.draw_line((40, y), (295, y))
                for x in (40, 135, 295):
                    page.draw_line((x, 150), (x, 210))
                page.insert_text((125, 169), "TotalScore", fontsize=10)
                page.insert_text((60, 199), "Present", fontsize=10)
                page.insert_text((150, 199), "5", fontsize=10)
                document.save(path)
            legacy = read_source(path)
            parsed = read_source(path, split_pdf_tables=True)
        self.assertEqual(legacy, parsed)
        self.assertTrue(any("TotalScore" in row["text"] for row in parsed[1]))

    def test_captioned_merged_grid_keeps_its_own_values_note_and_pdf_cell_bounds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "limits.pdf"
            with pymupdf.open() as document:
                page = document.new_page()
                for top, number, label, units in ((150, 1, "Fine", "35"), (380, 2, "Coarse", "29")):
                    for x, start, end in ((40, 0, 88), (140, 0, 88), (225, 22, 66), (310, 0, 88)):
                        page.draw_line((x, top + start), (x, top + end))
                    for y, left in ((0, 40), (22, 140), (44, 40), (66, 40), (88, 40)):
                        page.draw_line((left, top + y), (310, top + y))
                    for x, y, literal in (
                        (110, -5, f"Table 6.{number} {label} Limits"),
                        (55, 27, "Item"), (192, 15, "Grade"), (152, 37, "Small"), (238, 37, "Large"),
                        (52, 58, "Content"), (153, 58, units[0]), (161.4, 58, units[1]),
                        (158.6, 58, "."), (240, 58, "2.0"), (54, 80, "Other"), (184, 80, "0.5"),
                    ):
                        page.insert_text((x, top + y), literal, fontsize=10)
                page.insert_text((44, 249), "Note: Apply the lower value when soaked.", fontsize=8)
                page.insert_text((45, 262), "2 Inspect the next material before use.", fontsize=8)
                document.save(path)
            _, rows = read_source(path, split_pdf_tables=True)
            _, old = read_source(path, split_pdf_tables=True, pdf_table_layout=4)
            self.assertFalse(any((row.get("table") or {}).get("caption") for row in old))
            fine, coarse = ([row for row in rows if (row.get("table") or {}).get("caption") == caption]
                            for caption in ("Table 6.1 Fine Limits", "Table 6.2 Coarse Limits"))
            self.assertEqual(fine[0]["table"]["columns"], ["Item", "Grade / Small", "Grade / Large"])
            self.assertEqual(fine[1]["table"]["cells"], ["Content", "3.5", "2.0"])
            self.assertEqual(fine[2]["table"]["cells"], ["Other", "0.5", "0.5"])
            self.assertEqual(coarse[1]["table"]["cells"], ["Content", "2.9", "2.0"])
            self.assertEqual(fine[-1]["kind"], "table_note")
            self.assertEqual(fine[-1]["text"], "Note: Apply the lower value when soaked.")
            self.assertEqual(coarse[-1]["kind"], "table_row")
            with pymupdf.open(path) as original:
                page, marks = _citation_highlights(original, fine[1], fine[1]["text"])
            self.assertEqual(page, 1)
            self.assertEqual(len(marks[page]), 3)
            self.assertTrue(all(rect.y0 == 194 and rect.y1 == 216 for rect in marks[page]))

    def test_numbered_table_aligns_small_unprinted_offsets_between_header_levels(self):
        with tempfile.TemporaryDirectory() as directory:
            for offset, recovered in ((4, True), (16, False)):
                with self.subTest(offset=offset):
                    path = Path(directory) / f"offset-{offset}.pdf"
                    with pymupdf.open() as document:
                        page = document.new_page()
                        for y, start in ((130, 50), (150, 120), (170, 120), (190, 50), (210, 50), (230, 50)):
                            page.draw_line((start, y), (440, y))
                        for x, top, bottom in (
                            (50, 130, 230), (120, 130, 230), (440, 130, 230),
                            (280 - offset, 150, 170), (200, 170, 230), (280, 170, 230), (360, 170, 230),
                        ):
                            page.draw_line((x, top), (x, bottom))
                        for x, y, value in (
                            (176, 124, "Table 11.1 Mode limits"),
                            (64, 164, "Measure"), (240, 143, "Settings"),
                            (159, 164, "Horizontal"), (320, 164, "Vertical"),
                            (132, 184, "Outer"), (213, 184, "Core"), (299, 184, "Core"), (372, 184, "Outer"),
                            (57, 204, "Width mm"), (135, 204, "15"), (215, 204, "6"),
                            (299, 204, "4"), (376, 204, "11"),
                            (57, 224, "Depth mm"), (135, 224, "7"), (215, 224, "8"),
                            (299, 224, "9"), (376, 224, "12"),
                        ):
                            page.insert_text((x, y), value, fontsize=10)
                        document.save(path)
                    _, earlier = read_source(path, split_pdf_tables=True, pdf_table_layout=6)
                    _, current = read_source(path, split_pdf_tables=True)
                    self.assertFalse(any(row.get("table") for row in earlier))
                    self.assertEqual(any(row.get("table") for row in current), recovered)
                    if recovered:
                        row = next(row for row in current if row["kind"] == "table_row")
                        self.assertEqual(row["table"]["columns"][2:4],
                                         ["Settings / Horizontal / Core", "Settings / Vertical / Core"])
                        self.assertEqual(row["table"]["cells"], ["Width mm", "15", "6", "4", "11"])
                        self.assertEqual(len(row["table"]["rects"]), 5)

    def test_ordinal_caption_keeps_two_neighboring_flat_tables_distinct(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "alternatives.pdf"
            with pymupdf.open() as document:
                page = document.new_page()
                for top, number, value in ((130, 3, "18"), (260, 4, "22")):
                    label = f"表格 {number}: 参数"
                    page.insert_text((40, top - 6), label, fontsize=9, fontname="china-s")
                    for offset in (0, 20, 40):
                        page.draw_line((40, top + offset), (448, top + offset))
                    for x in (40, 182, 448):
                        page.draw_line((x, top), (x, top + 40))
                    for x, offset, text in ((52, 14, "Setting"), (224, 14, "Limit"), (52, 34, "Standard"),
                                            (224, 34, value)):
                        page.insert_text((x, top + offset), text, fontsize=10)
                document.save(path)
            _, old = read_source(path, split_pdf_tables=True, pdf_table_layout=6)
            _, rows = read_source(path, split_pdf_tables=True)
            self.assertFalse(any((row.get("table") or {}).get("caption") for row in old))
            tables = [row["table"] for row in rows if row["kind"] == "table_row"]
            self.assertEqual([(t["caption"], t["cells"]) for t in tables],
                             [("表格 3: 参数", ["Standard", "18"]), ("表格 4: 参数", ["Standard", "22"])])
            self.assertNotEqual(tables[0]["id"], tables[1]["id"])

    def test_separate_paragraphs_with_staggered_baselines_do_not_mix(self):
        left = ["Time selection", "Choose the hour and",
                "turn the dial a little past the desired point", "before returning it to the mark.",
                "Push the dial in to restart."]
        right = ["Label selection", "First check the label number and",
                 "look for the selected label in the location list", "before moving the tray.",
                 "Close the tray to save the label."]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "independent-columns.pdf"
            lines = [(43, 70, "Wide shared title for two unrelated operating procedures")]
            lines.extend((x, y, t) for n, pair in enumerate(zip(left, right))
                         for x, y, t in ((40, 150 + n * 13, pair[0]), (350, 154 + n * 13, pair[1])))
            pdf(path, lines)
            old_hash, old = read_source(path, pdf_reading_order="legacy")
            current_hash, current = read_source(path)
        self.assertEqual(old_hash, current_hash)
        joined = "\n".join(r["text"] for r in current)
        for item in left + right:
            self.assertEqual(joined.count(item), 1)
        self.assertEqual([joined.index(item) for item in left + right],
                         sorted(joined.index(item) for item in left + right))
        self.assertTrue(any("hour" in r["text"] and "turn the dial" in r["text"] for r in current))
        self.assertTrue(any("label number" in r["text"] and "selected label" in r["text"] for r in current))
        self.assertNotEqual(old, current)
        self.assertTrue(all(r["page"] == 1 for r in current))

    def test_keeps_single_column_and_horizontal_rows(self):
        lines = [(45, 150 + i * 16, f"Original reading order number {i}.") for i in range(12)]
        table = [(x, 380 + i * 17, cell) for i in range(5)
                 for x, cell in ((46, f"T{i}"), (185, f"{i}"), (390, "OK"))]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "single-column.pdf"
            pdf(path, lines + table)
            self.assertEqual(read_source(path), read_source(path, pdf_reading_order="legacy"))

    def test_nested_columns_stop_before_following_section(self):
        rows = [(34, 77, "This introduction spans both of the neighboring subsections.")]
        left = ["Unseal the outer container.", "Use the guide on the front panel.",
                "Lift the plate with both handles.", "Leave the empty tray on the cart."]
        middle = ["Check all dates on the card.", "Return older papers to the marker.",
                  "Examine any unassigned text label.", "Sign the card after that check."]
        outer = [f"Other topic line {i} describes a different process." for i in range(12)]
        rows += [(x, y, t) for n, pair in enumerate(zip(left, middle))
                 for x, y, t in ((35, 140 + n * 14, pair[0]), (205, 141 + n * 14, pair[1]))]
        rows += [(395, 101 + n * 12, t) for n, t in enumerate(outer)]
        rows += [(34, 260, "A later section again runs across both narrow columns.")]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested-columns.pdf"
            pdf(path, rows)
            joined = "\n".join(r["text"] for r in read_source(path)[1])
        expected = [*left, *middle, "A later section again", *outer]
        self.assertEqual([joined.index(item) for item in expected], sorted(joined.index(item) for item in expected))
