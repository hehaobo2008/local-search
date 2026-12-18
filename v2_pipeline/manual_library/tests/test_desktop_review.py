import hashlib
import os
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from v2_pipeline.manual_library import __main__ as cli
from v2_pipeline.manual_library.desktop import _Window
from v2_pipeline.manual_library.parent_reader import ParentReader


class DesktopEntryTest(unittest.TestCase):
    def test_normal_entry_uses_parent_reader_and_legacy_is_selectable(self):
        with patch("v2_pipeline.manual_library.desktop.launch") as launch:
            self.assertEqual(cli.main(["desktop"]), 0)
            reader = launch.call_args.kwargs["reader"]
            self.assertIsInstance(reader, ParentReader)
            self.assertTrue(reader.condition_witnesses)
        reader = cli._parent_reader(cli._args(["ask"]))
        self.assertIsInstance(reader, ParentReader)
        self.assertTrue(reader.condition_witnesses)
        self.assertIsNone(cli._parent_reader(cli._args(["ask", "--reader", "legacy"])))

    def test_normal_import_builds_a_path_index_and_model_extraction_is_selectable(self):
        record = {"reused": False, "doc_title": "示例", "doc_key": "example", "version_id": "version",
                  "article_count": 2, "rule_count": 0, "link_count": 0}
        model = Mock()
        with patch.object(cli, "ingest", return_value=record) as ingest, patch.object(cli, "_emit"), \
                patch.object(cli, "local_gguf_client", return_value=(model, "digest")) as installed:
            self.assertEqual(cli.main(["ingest", "example.pdf"]), 0)
            installed.assert_not_called()
            self.assertIsNone(ingest.call_args.kwargs["index_context"].client)

            self.assertEqual(cli.main(["ingest", "example.pdf", "--model", "local-index-model"]), 0)
            installed.assert_called_once_with("local-index-model", "manual_index")
            self.assertEqual(ingest.call_args.args[3:5], (model, "digest"))
            self.assertIsNone(ingest.call_args.kwargs["index_context"])


class DesktopReviewPassagesTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.root.withdraw()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "original.txt"
        self.file.write_text("正式段。\n补充段。\n", encoding="utf-8")
        self.version = hashlib.sha256(self.file.read_bytes()).hexdigest()
        with patch.object(_Window, "_start"):
            self.window = _Window(self.root, tmp.name, None)
        self.addCleanup(self.window.close)
        self.window.catalog = Mock()

    def item(self, number, source, text):
        return dict(article_id=f"case:version:p{number}", version_id=self.version,
                    source_id=source, role_tag="程序分配的角色", doc_title="示例手册",
                    locator=f"第{number}行", full_text=text, snippet=text)

    def test_toggle_filters_duplicates_and_opens_selected_original(self):
        formal = self.item(1, "S1", "正式段。")
        extra = self.item(2, "S2", "补充段。")
        result = {"query": "查一项规定", "notice": "", "groups": [{
            "scenario_label": "示例", "completeness": "COMPLETE", "items": [formal],
            "summary": {"text": "正式结论 [S1]"}}],
            "review_passages": [{**formal, "source_id": "S4"}, extra, {**extra, "source_id": "S7"}]}
        self.window._answered(result)
        self.assertEqual(list(self.window.items.values()), [formal])
        self.assertEqual(self.window.review_toggle.cget("text"), "其他待核对原文（1）")
        conclusion = self.window.summary.get("1.0", "end-1c")
        self.window.review_toggle.invoke()
        self.root.update_idletasks()
        self.assertEqual(list(self.window.items.values()), [extra])
        selected, = self.window.evidence.selection()
        self.assertEqual(self.window.evidence.set(selected, "role"), "待核对")
        self.assertEqual(self.window.evidence.set(selected, "source"), "")
        self.assertEqual(self.window.original.get("1.0", "end-1c"), extra["full_text"])
        self.assertEqual(self.window.summary.get("1.0", "end-1c"), conclusion)
        self.window.catalog.get.return_value = dict(original_file=str(self.file), source_sha256=self.version,
                                                     version_id=self.version)
        launcher = "os.startfile" if os.name == "nt" else "subprocess.Popen"
        with patch(launcher) as external:
            self.window.open_button.invoke()
            deadline = time.monotonic() + 5
            while self.window.busy and time.monotonic() < deadline:
                self.root.update()
                time.sleep(.005)
            self.assertFalse(self.window.busy)
            self.window.catalog.get.assert_called_once_with(extra["article_id"])
            external.assert_called_once()
        self.window.review_toggle.invoke()
        self.assertEqual(list(self.window.items.values()), [formal])
        selected, = self.window.evidence.selection()
        self.assertEqual(self.window.evidence.set(selected, "source"), "S1")
        self.assertEqual(self.window.summary.get("1.0", "end-1c"), conclusion)
        self.assertEqual(result["groups"][0]["items"], [formal])

    def test_unanswered_stays_unanswered_and_new_search_resets_review(self):
        extra = self.item(2, "S2", "补充段。")
        result = {"query": "缺证", "notice": "依据不足", "groups": [], "review_passages": [extra]}
        self.window._answered(result)
        self.assertFalse(self.window.evidence.get_children())
        self.window.review_toggle.invoke()
        self.assertEqual(self.window.summary.get("1.0", "end-1c"), "依据不足")
        self.window.review_toggle.invoke()
        self.assertFalse(self.window.evidence.selection())
        self.assertEqual(self.window.original.get("1.0", "end-1c"), "")
        self.assertIn("disabled", self.window.open_button.state())
        self.window._scope_changed()
        self.window._searched(("普通检索", [{**extra, "text": extra["full_text"]}]))
        self.assertFalse(self.window.review_toggle.grid_info())
        self.assertEqual(self.window.evidence.set(self.window.evidence.selection()[0], "role"), "原文匹配")
        self.window._answered({"query": "历史结果", "notice": "依据不足", "groups": []})
        self.assertFalse(self.window.review_toggle.grid_info())
        self.assertFalse(self.window.evidence.get_children())

    def test_partial_steps_link_to_the_selected_occurrence_of_repeated_original(self):
        original = "🔷按左键。回到起点。绿线按右键。回到起点。"
        first, last = original.index("按左键"), original.rindex("回到起点。")
        spans = [{"key": "S1.1", "start": 0, "end": first + 4, "quote": original[:first + 4]},
                 {"key": "S1.4", "start": last, "end": len(original), "quote": original[last:]}]
        item = {**self.item(1, "S1", original), "snippet": spans[0]["quote"], "segments": spans}
        step = {"scope": "", "text": "回到起点。", "source_ids": ["S1"], "source_keys": ["S1.4"]}
        group = {"scenario_label": "寄件台", "completeness": "PARTIAL", "summary": {"text": ""},
                 "items": [item], "verified_steps": [step], "missing_note": "负责人缺少依据"}
        self.window._answered({"query": "下一步呢？", "groups": [group], "notice": ""})
        summary = self.window.summary.get("1.0", "end-1c")
        self.assertIn("已核实　回到起点。 [S1.4]", summary)
        self.assertIn("依据不足　负责人缺少依据", summary)
        first_item, last_item = self.window.evidence.get_children()
        self.assertEqual(self.window.evidence.set(first_item, "source"), "S1.1")
        self.assertEqual(self.window.evidence.set(last_item, "source"), "S1.4")
        self.window.evidence.selection_set(last_item)
        self.window._show_item()
        widget = self.window.original
        self.assertEqual(widget.get("1.0", "quote.first"), original[:last])
        self.assertEqual(widget.get("quote.first", "quote.last"), "回到起点。")
        self.assertEqual(widget.get("quote.last", "end-1c"), "")


if __name__ == "__main__":
    unittest.main()
