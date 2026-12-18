"""Check physical source ranges without weakening the complete-section policy."""
import unittest
from unittest.mock import patch

from v2_pipeline.manual_library.parent_blocks import ParentIndex, _bounded_sections
from v2_pipeline.manual_library.parent_reader import Packet, _scope_gap
from v2_pipeline.manual_library.tests.test_parent_reader import Catalog, source


class PrintedBoundaries(unittest.TestCase):
    def test_a_complete_opening_heading_can_span_several_lines(self):
        outline = [("Guide / Intake", "Intake", 2), ("Guide / Long intake title", "Long intake title", 3),
                   ("Guide / Exit", "Exit", 4)]
        for lines in (["Long intake", "title"], ["Long", "intake", "title"]):
            with self.subTest(lines=lines):
                rows = [source(1, "", "Intake", 2, kind="heading"),
                        source(2, "", "\n".join(["Earlier body.", *lines]), 2, pages=[2, 3],
                               line_start=8, line_end=len(lines)),
                        source(3, "", "The new process begins.", 3, line_start=len(lines)+1, line_end=len(lines)+1),
                        source(4, "", "Exit", 4, kind="heading")]
                blocks = _bounded_sections(rows, outline, ())
                self.assertEqual(blocks[2][1].section[1], outline[1][0])
                self.assertEqual(blocks[2][1].rows, (rows[2],))
                self.assertEqual(blocks[0][1].rows, tuple(rows[:2]))
                header = [{"kind": "page_header", "page": 3, "line_start": 1, "line_end": 1, "text": "Paper"}]
                self.assertNotIn(2, _bounded_sections(rows, outline, header))
                for mismatch in ({"pages": [1, 2, 3]}, {"line_end": len(lines)+1}, {"kind": "table_row"},
                                 {"text": "Earlier body.\nA different\ntitle"}):
                    bad = [rows[0], {**rows[1], **mismatch}, *rows[2:]]
                    self.assertNotIn(2, _bounded_sections(bad, outline, ()))
                rows[2]["line_start"] += 1
                self.assertNotIn(2, _bounded_sections(rows, outline, ()))

    def test_unique_printed_heading_between_confirmed_siblings_beats_page_hint(self):
        outline = [("应用 / 第一项", "第一项", 2), ("应用 / 第二项", "第二项", 2), ("应用 / 第三项", "第三项", 4)]
        rows = [source(1, "", "第一项", 2, kind="heading"),
                source(2, "", "第二项", 3, kind="heading"),
                source(3, "", "本项只使用原件。", 3),
                source(4, "", "第三项", 4, kind="heading")]
        end, block = _bounded_sections(rows, outline, ())[1]
        self.assertEqual((end, block.section[1], block.whole), (3, "应用 / 第二项", True))
        self.assertEqual(block.rows, tuple(rows[1:3]))
        module = "v2_pipeline.manual_library.parent_blocks"
        index = ParentIndex(None)
        with (patch(module + ".pdf_navigation", return_value=(outline, {})),
              patch(module + ".pdf_contents_pages", return_value=set()),
              patch(module + ".pdf_contents_openers", return_value={})):
            index.load_rows("guide", [{**row, "original_file": "fixture.pdf"} for row in rows])
        self.assertEqual(index.directory_page(block.section), 3)
        self.assertEqual(index.outlines["guide"]["应用 / 第一项"], (2, 3))
        for bad in ([rows[0], rows[1], rows[1], *rows[2:]],
                    [rows[0], {**rows[1], "kind": "passage"}, *rows[2:]],
                    [rows[0], {**rows[1], "text": "第二项（其他）"}, *rows[2:]], rows[:-1]):
            self.assertNotIn(1, _bounded_sections(bad, outline, ()))
        changed = [outline[0], ("另一章 / 第二项", "第二项", 2), outline[2]]
        self.assertNotIn(1, _bounded_sections(rows, changed, ()))
        repeated = [*outline, ("另一章 / 第二项", "第二项", 8)]
        self.assertNotIn(1, _bounded_sections(rows, repeated, ()))
        collision = source(5, "", "限制\n第二项\n仍需授权。", 3)
        ambiguous = [rows[0], collision, *rows[1:]]
        self.assertNotIn(2, _bounded_sections(ambiguous, outline, ()))

    def test_consecutive_unlocated_sections_do_not_bootstrap_one_another(self):
        outline = [(f"Guide / Part {i}", f"Part {i}", hint) for i, hint in enumerate((1, 1, 2, 4), 1)]
        rows = [source(i, "", f"Part {i}", i, kind="heading") for i in range(1, 5)]
        self.assertEqual(_bounded_sections(rows, outline, ()), {})


class PrintedPagePointers(unittest.TestCase):
    def test_only_two_already_selected_passages_in_the_same_edition_can_connect(self):
        for mode in ("valid", "no_offset", "wrong_offset", "edition", "snapshot", "ambiguous",
                     "uncited", "bare_number", "incomplete", "page_count"):
            with self.subTest(mode=mode):
                pointer = {"bare_number": "(14)", "page_count": "(page 14 of 31)"}.get(mode, "（Page 14）")
                origin = source(1, "", "After clearance use the dock " + pointer, 5, chapter="Procedure")
                target = source(2, "", "The dock uses the green lane.", 17, chapter="Lane")
                if mode == "edition":
                    target["version_id"] = "prior"
                if mode == "snapshot":
                    target["snapshot_id"] = "other"
                other = source(3, "", "A different lane applies to returns.", 17, chapter="Returns")
                rows = [origin, target, other]
                index = ParentIndex(Catalog(rows, {}))
                index.load_rows("guide", rows)
                if mode != "no_offset":
                    index.page_offsets["guide"] = {"": 2 if mode == "wrong_offset" else 3}
                blocks = [index.parents[r["article_id"]] for r in rows]
                if mode == "incomplete":
                    from dataclasses import replace
                    blocks[1] = replace(blocks[1], whole=False)
                excerpts = [(r, b, r["text"]) for r, b in zip(rows, blocks)]
                if mode == "uncited":
                    excerpts[0] = (origin, blocks[0], "After clearance")
                selected = excerpts if mode == "ambiguous" else excerpts[:2]
                links = list(index.co_citation_links(selected))
                self.assertEqual(links, [(origin["article_id"], target["article_id"])] if mode == "valid" else [])
                if mode in ("valid", "wrong_offset", "no_offset", "ambiguous"):
                    packet = Packet.build(blocks)
                    refs = {"A1": {"proof": [f"P{i+1}.1" for i in range(len(selected))]}}
                    self.assertEqual(bool(_scope_gap(index, packet, refs)), mode != "valid")
