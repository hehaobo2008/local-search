import hashlib
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from v2_pipeline.manual_library.sources import MAX_CHARS, PDF_OUTLINE_LAYOUT, read_source


class SourceStructureTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)

    def test_contiguous_articles_hierarchy_exact_slices_and_hash(self):
        path = self.directory / "新资料.md"
        data = ("# 操作说明\r\n\r\n第一章 日常登记\r\n第一节 起始\r\n"
                "第十六条　接受申请，\r\n核对纸单后登记。第１７条　归还前检查。\r\n"
                "第二章 移交\r\n第十八条 见第十六条办理。\r\n").encode("utf-8-sig")
        path.write_bytes(data)
        sha, all_rows = read_source(path)
        self.assertEqual(sha, hashlib.sha256(data).hexdigest())
        rows = [r for r in all_rows if r["kind"] == "passage"]
        self.assertEqual([r["article_token"] for r in rows], ["第16条", "第17条", "第18条"])
        self.assertEqual([(r["line_start"], r["line_end"]) for r in rows], [(5, 6), (6, 6), (8, 8)])
        self.assertEqual(rows[0]["text"], "第十六条　接受申请，\r\n核对纸单后登记。")
        self.assertEqual(rows[0]["chapter"], "操作说明 / 第一章 日常登记 / 第一节 起始")
        self.assertEqual(rows[-1]["chapter"], "操作说明 / 第二章 移交")
        for row in all_rows:
            self.assertIn(row["text"], data.decode("utf-8-sig"))
            self.assertEqual(row["page"], -1)

    def test_numbered_headings_lone_paragraphs_decimal_and_long_chunks(self):
        path = self.directory / "调度.txt"
        long_rule = "1.2.1 测量值为 3.5，不得直接取整。" + ("甲乙丙丁。" * 250)
        path.write_text(f"1 起始\n1.2 日常\n{long_rule}\n2 转移\n第一份资料。\n第二份资料。", encoding="utf-8")
        _, rows = read_source(path)
        chunks = [r for r in rows if r["article_no"] == "1.2.1"]
        self.assertGreater(len(chunks), 2)
        self.assertEqual("".join(r["text"] for r in chunks), long_rule)
        self.assertTrue(all(len(r["text"]) <= MAX_CHARS and r["line_start"] == r["line_end"] == 3 for r in chunks))
        self.assertEqual(chunks[0]["chapter"], "1 起始 / 1.2 日常")
        self.assertEqual(rows[-1]["chapter"], "2 转移")
        self.assertTrue(all(r["page"] == -1 for r in rows))

    def test_markdown_fence_is_an_exact_block_with_no_structural_interpretation(self):
        path = self.directory / "symbol.md"
        fence = "\r\n".join(["````x", "A:", "\t- B", "", "# C", "第一条 D。第二条 E", "```", "  Z  ", "````` "])
        path.write_bytes(("# H\r\n" + fence + "\r\n## H2\r\nM\r\nN").encode())
        _, rows = read_source(path)
        self.assertEqual([r["kind"] for r in rows], ["heading", "code", "heading", "passage"])
        self.assertEqual((rows[1]["text"], rows[1]["line_start"], rows[1]["line_end"]), (fence, 2, 10))
        self.assertEqual((rows[1]["chapter"], rows[1]["article_no"]), ("H", ""))
        self.assertEqual((rows[-1]["text"], rows[-1]["chapter"]), ("M\r\nN", "H / H2"))

    def test_markdown_paragraph_and_list_continuations_keep_source_coordinates(self):
        path = self.directory / "symbol.markdown"
        lines = ["H", "===", "A", "B", "", "- K", "  XA", "", "  XB", "+ L", "  XC",
                 "", "P", "Q", "", "U", "----", "1. Z", "   XV", "", "S"]
        path.write_bytes("\n".join(lines).encode())
        _, rows = read_source(path)
        expected = [(1, 2), (3, 4), (6, 9), (10, 11), (13, 14), (16, 17), (18, 19), (21, 21)]
        self.assertEqual([(r["line_start"], r["line_end"]) for r in rows], expected)
        for r, (start, end) in zip(rows, expected):
            self.assertEqual(r["text"], "\n".join(lines[start - 1:end]))
        self.assertEqual(rows[-1]["chapter"], "H / U")
        self.assertEqual(rows[-1]["article_no"], "")

    def test_explicit_markdown_table_preserves_each_quoted_row_and_its_header(self):
        path = self.directory / "规程.md"
        lines = ["# 防护件", "", "| 型号 | 记录频率 | 保养 |", "| --- | :---: | --- |",
                 r"| GV | 两天 | 外罩\|导槽 |", "| GV MAX | 一天 | 内芯 |", "", "另见下章。"]
        path.write_bytes("\r\n".join(lines).encode("utf8"))
        _, rows = read_source(path)
        header, row1, row2 = rows[1:4]
        self.assertEqual([r["kind"] for r in (header, row1, row2)], ["table_header", "table_row", "table_row"])
        self.assertEqual([r["text"] for r in (header, row1, row2)], [lines[i] for i in (2, 4, 5)])
        self.assertEqual([r["line_start"] for r in (header, row1, row2)], [3, 5, 6])
        self.assertEqual(header["table"], {"id": "md:3", "columns": ["型号", "记录频率", "保养"]})
        self.assertEqual(row1["table"]["cells"], ["GV", "两天", r"外罩\|导槽"])
        self.assertEqual(row2["table"]["cells"], ["GV MAX", "一天", "内芯"])
        _, previous = read_source(path, split_markdown_tables=False)
        self.assertEqual(previous[1]["text"], "\r\n".join(lines[2:6]))
        self.assertNotIn("table", previous[1])

    def test_markdown_definitions_keep_term_scope_and_exact_original_locations(self):
        path = self.directory / "选项.md"
        lines = ["# 导出", "", "`--lookup-path`", "", ":   使用列出的目录。", "    按原顺序查找。",
                 "", "    在关闭选项时可使用内置路径。", "", "`--fallback`",
                 "~   在前一查找没有结果时执行。", "", "普通说明。", "", "```", "文档中的示例文字", ":   仅为例子", "```"]
        original = "\r\n".join(lines)
        path.write_bytes(original.encode("utf8"))
        _, rows = read_source(path)
        first, continuation, second, plain = [
            next(r for r in rows if r["line_start"] == line) for line in (5, 8, 11, 13)]
        self.assertEqual([r["chapter"] for r in (first, continuation, second, plain)],
                         ["导出 / `--lookup-path`", "导出 / `--lookup-path`", "导出 / `--fallback`", "导出"])
        self.assertTrue(all(r["text"] in original for r in rows))
        self.assertEqual([r["text"] for r in rows if r["kind"] == "heading"],
                         [lines[0], lines[2], lines[9]])
        self.assertEqual(rows[-1]["text"], "\r\n".join(lines[14:]))
        _, legacy = read_source(path, split_markdown_definitions=False)
        self.assertEqual(legacy[1]["kind"], "passage")
        self.assertTrue(all(r["chapter"] == "导出" for r in legacy))

    def test_long_unclosed_markdown_fence_splits_reversibly_without_fake_markers(self):
        path = self.directory / "symbol.md"
        lines = ["- X", "  A", "", "    ~~~", "    : " + "xy;" * MAX_CHARS, "", "\tZ", "    # H"]
        path.write_bytes("\r\n".join(lines).encode())
        _, rows = read_source(path)
        code = [r for r in rows if r["kind"] == "code"]
        self.assertGreater(len(code), 1)
        self.assertEqual("".join(r["text"] for r in code), "\r\n".join(lines[3:]))
        self.assertTrue(all(len(r["text"]) <= MAX_CHARS and not r["chapter"] for r in code))
        self.assertEqual((code[0]["line_start"], code[-1]["line_end"]), (4, 8))
        self.assertEqual(rows[0]["text"], "- X\r\n  A")

    def test_docx_styles_hyperlinks_tables_empty_and_manual_breaks(self):
        path = self.directory / "交接.docx"
        ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        with ZipFile(path, "w") as z:
            z.writestr("word/styles.xml", f'<w:styles {ns}><w:style w:styleId="Root"><w:pPr>'
                       '<w:outlineLvl w:val="0"/></w:pPr></w:style><w:style w:styleId="Custom">'
                       '<w:basedOn w:val="Root"/></w:style></w:styles>')
            z.writestr("word/document.xml", f'<w:document {ns}><w:body><w:p><w:pPr>'
                       '<w:pStyle w:val="Custom"/></w:pPr><w:r><w:t>外部目录</w:t></w:r></w:p>'
                       '<w:p/><w:p><w:r><w:t>第一条 开始</w:t><w:br/><w:t>继续</w:t></w:r></w:p>'
                       '<w:tbl><w:tr><w:tc><w:p><w:hyperlink><w:r><w:t>原表单元</w:t>'
                       '</w:r></w:hyperlink></w:p></w:tc></w:tr></w:tbl>'
                       '<w:p><w:r><w:t>第二条 完成</w:t></w:r></w:p></w:body></w:document>')
        _, rows = read_source(path)
        self.assertEqual([r["text"] for r in rows], ["外部目录", "第一条 开始\n继续", "原表单元", "第二条 完成"])
        self.assertEqual([r["line_start"] for r in rows], [1, 3, 4, 5])
        self.assertTrue(all(r["chapter"] == "外部目录" and "段" in r["locator"] for r in rows))

    def test_direct_word_outline_metadata_does_not_hide_substantive_prose(self):
        path = self.directory / "说明.docx"
        ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        paragraph = ("设备周转开始前，由接收人员确认当日移交记录已登记。"
                     "送回库房后妥善保管，由下一班工作人员核实清单中的编号与数量。")
        with ZipFile(path, "w") as z:
            z.writestr("word/document.xml", f'<w:document {ns}><w:body>'
                       '<w:p><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:r><w:t>周转事项</w:t></w:r></w:p>'
                       '<w:p><w:pPr><w:outlineLvl w:val="6"/></w:pPr>'
                       f'<w:r><w:t>{paragraph}</w:t></w:r></w:p>'
                       '<w:p><w:pPr><w:outlineLvl w:val="6"/></w:pPr><w:r><w:t>值班安排</w:t></w:r></w:p>'
                       '<w:p><w:r><w:t>下班前核对记录。</w:t></w:r></w:p></w:body></w:document>')
        _, rows = read_source(path)
        self.assertEqual([r["kind"] for r in rows], ["heading", "passage", "heading", "passage"])
        self.assertEqual(rows[1]["text"], paragraph)
        self.assertEqual((rows[1]["chapter"], rows[1]["line_start"]), ("周转事项", 2))
        self.assertEqual(rows[3]["chapter"], "周转事项 / 值班安排")

    def test_pdf_lines_roam_between_pages_and_rejects_image_plus_page_number(self):
        import pymupdf

        path = self.directory / "纸本.pdf"
        with pymupdf.open() as src:
            page = src.new_page()
            page.insert_text((60, 90), "1 Main rules")
            page.insert_text((60, 160), "Ready to check.\nRecord the item.")
            src.new_page()
            page = src.new_page()
            page.insert_text((60, 100), "Keep this record.")
            src.save(path)
        _, rows = read_source(path)
        row = next(r for r in rows if "Record the item." in r["text"])
        self.assertEqual((row["page"], row["line_start"], row["line_end"]), (1, 2, 3))
        self.assertEqual((rows[-1]["page"], rows[-1]["line_start"]), (3, 1))
        self.assertEqual(rows[-1]["chapter"], "1 Main rules")
        scan = self.directory / "需识别.pdf"
        with pymupdf.open(path) as src:
            page = src.new_page()
            pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 40, 40), False)
            pix.clear_with(128)
            page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
            page.insert_text((260, page.rect.height - 10), "4")
            src.save(scan)
        with self.assertRaisesRegex(ValueError, "第 4 页.*OCR"):
            read_source(scan)

    def test_white_image_separator_preserves_physical_pdf_pages(self):
        import pymupdf

        path = self.directory / "带空白封面.pdf"
        with pymupdf.open() as pdf:
            cover = pdf.new_page()
            white = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 24, 24), False)
            white.clear_with(255)
            cover.insert_image(cover.rect, pixmap=white, keep_proportion=False)
            page = pdf.new_page()
            page.insert_text((60, 90), "Original rule on the second physical page.")
            pdf.save(path)
        _, rows = read_source(path)
        self.assertEqual([(row["page"], row["text"]) for row in rows],
                         [(2, "Original rule on the second physical page.")])

    def test_pdf_article_number_and_body_share_one_original_row_when_aligned(self):
        import pymupdf

        path = self.directory / "独立标号.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((55, 100), "第十条", fontname="china-s", fontsize=12)
            page.insert_text((116, 100), "完成检查后由记录岗签认。", fontname="china-s", fontsize=12)
            page.insert_text((55, 170), "第十一条", fontname="china-s", fontsize=12)
            page.insert_text((116, 200), "这一段不与条号处于同一印刷行。", fontname="china-s", fontsize=12)
            doc.save(path)

        _, older = read_source(path, pdf_outline_layout=5)
        _, current = read_source(path, pdf_outline_layout=PDF_OUTLINE_LAYOUT)
        self.assertEqual([r["text"] for r in older if r["article_no"] == "第十条"],
                         ["第十条", "完成检查后由记录岗签认。"])
        (combined,) = [r for r in current if r["article_no"] == "第十条"]
        self.assertEqual(combined["text"], "第十条完成检查后由记录岗签认。")
        self.assertEqual((combined["page"], combined["line_start"], combined["line_end"]), (1, 1, 1))
        self.assertEqual([r["text"] for r in current if r["article_no"] == "第十一条"],
                         ["第十一条", "这一段不与条号处于同一印刷行。"])

    def test_pdf_cross_reference_does_not_create_an_article_at_a_line_or_page_break(self):
        import pymupdf

        path = self.directory / "跨页引用.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 130), "第七条　相关文件应当采用", fontname="china-s", fontsize=12)
            page = doc.new_page()
            page.insert_text((72, 100), "第十条第二款所列的格式。第十条第（三）项规定的附件应随文件提交。", fontname="china-s", fontsize=12)
            page.insert_text((72, 140), "第八条　收件后核对编号。", fontname="china-s", fontsize=12)
            doc.save(path)

        _, legacy = read_source(path, pdf_outline_layout=12)
        self.assertIn("第十条", {r["article_no"] for r in legacy})
        _, current = read_source(path, pdf_outline_layout=PDF_OUTLINE_LAYOUT)
        self.assertEqual([r["article_no"] for r in current], ["第七条", "第八条"])
        self.assertEqual(current[0]["pages"], [1, 2])
        self.assertIn("第十条第二款所列的格式。第十条第（三）项规定的附件", current[0]["text"])
        self.assertIn("第2页", current[0]["locator"])

    def test_empty_unsupported_and_encoding(self):
        path = self.directory / "空.md"
        path.write_text("\n  ", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "正文"):
            read_source(path)
        path.write_bytes(b"\x80\xff")
        with self.assertRaises(UnicodeError):
            read_source(path)
        with self.assertRaisesRegex(ValueError, "格式"):
            read_source(self.directory / "源图片.png")


if __name__ == "__main__":
    unittest.main()
