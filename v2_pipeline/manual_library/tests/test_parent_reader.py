from contextlib import nullcontext
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import pymupdf

from v2_pipeline.manual_library.fact_checks import requested_table_value_is_blank, table_bound_conflicts, table_redirect_conflicts
from v2_pipeline.eval.contract import validate_answer_group
from v2_pipeline.manual_library.condition_review import prepare
from v2_pipeline.manual_library.intent_reader import IntentReader
from v2_pipeline.manual_library.parent_blocks import ParentBlock, ParentIndex, _bounded_sections
from v2_pipeline.manual_library.parent_reader import Packet, ParentReader, _initial_packet, _pack_initial
from v2_pipeline.manual_library.scope_checks import printed_choice_conflicts
from v2_pipeline.manual_library.source_outline import pdf_navigation
from v2_pipeline.manual_library.verification.run_questions import verify_group_locations


def source(n, article, text, page, *, chapter="办理", kind="passage", **extra):
    return {"article_id": f"guide:snapshot:p{n}", "doc_key": "guide", "snapshot_id": "snapshot",
            "version_id": "version", "doc_title": "手册", "chapter": chapter, "article_no": article,
            "article_token": article, "text": text, "locator": f"第{page}页 第{n}行", "kind": kind, "page": page, **extra}


class Catalog:
    def __init__(self, rows, searches, *, layout=()):
        self.rows = {r["article_id"]: r for r in rows}
        self.searches = searches
        self.queries = []
        self.layout = layout

    def read_view(self):
        return nullcontext(self)

    def named_document(self, question):
        return None

    def ordered_sources(self, doc_key):
        return [r for r in self.rows.values() if r["doc_key"] == doc_key]

    def source_layout(self, article_id):
        return self.layout

    def search(self, query, limit, doc_key):
        self.queries.append(query)
        return self.searches[query]

    def version_passages(self, codes, doc_key):
        return self.searches.get(tuple(codes), ())

    def related(self, article_id, limit):
        return []

    def get(self, article_id):
        return self.rows.get(article_id)


class Client:
    num_ctx = 8192

    def __init__(self, callback):
        self.calls = []
        self.callback = callback

    def generate(self, prompt, **options):
        payload = json.loads(prompt.rsplit("\n", 1)[1])
        self.calls.append(payload)
        return SimpleNamespace(parsed=self.callback(payload, len(self.calls)), meta={}, error=None, invalid_reason=None)


def proof(payload, text):
    return next(k for block in payload["sources"] for mapping in block["original"]
                for k, excerpt in mapping.items() if text in excerpt)


def decision(status, items, missing="", lookup=""):
    return {"status": status, "answers": items, "missing": missing, "lookup": lookup, "section": ""}


class ParentReaderTests(unittest.TestCase):
    def test_explicit_choice_scope_cannot_certify_the_wrong_named_type(self):
        current = "我用的是 MX-4 控制器"
        question = current + "。用哪一类接口，送到哪里？"
        same_scope = source(1, "第1条", "MX-4 控制器使用串行接口。", 2)
        other_scope = source(2, "第2条", "MX-40 或 MX-60 控制器中的记录应送到机柜。", 3)
        catalog = Catalog([same_scope, other_scope], {question: [same_scope, other_scope]})

        def respond(payload, call):
            current_key = proof(payload, "使用串行接口")
            other_key = proof(payload, "送到机柜")
            if call == 1:
                return decision("COMPLETE", [{"answer": "串行接口。", "proof": [current_key]},
                                             {"answer": "送到机柜。", "proof": [other_key]}])
            facts = list(payload["stated_facts"])
            return {"status": "COMPLETE", "supported": ["A1", "A2"], "missing": "", "bindings": {
                "A1": {"kind": "CASE", "facts": facts, "proof": [current_key]},
                "A2": {"kind": "CASE", "facts": facts, "proof": [other_key]},
            }}

        client = Client(respond)
        result = ParentReader(condition_witnesses=True).ask(catalog, client, question)
        group, = result["groups"]
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertIn("MX-4 控制器", group["missing_note"])
        self.assertEqual([row["text"] for row in group["candidate_steps"]], [same_scope["text"]])
        verify_group_locations(group, catalog)

    def test_named_type_scope_allows_current_type_examples_and_comparisons(self):
        stated = "我用的是 PX-8 记录器"
        original = "PX-8 或 PX-9 记录器中的文件至少等于标称容量。"
        different = "PX-9 或 PX-11 记录器中的文件应送到机柜。"
        for question, text in ((stated + "。如何处理？", original),
                               (stated + "。如何处理？", "例如，" + different),
                               (stated + "。如何处理？", "不适用：" + different),
                               (stated + "。PX-9 和我用的型号有何不同？", different)):
            with self.subTest(question=question, text=text):
                self.assertFalse(printed_choice_conflicts(question, [stated], [{"original": [{"P1.1": text}]}], {"P1.1"}))

    def test_checkbox_scope_uses_a_label_and_both_printed_branches(self):
        originals = [{"original": [{"P1.1": "Save a local copy with the export:"},
                                   {"P2.1": "– If unchecked, export the manifest only."},
                                   {"P3.1": "– If checked, include the current records."}]}]
        checked, unchecked = "我勾了 Save a local copy", "我没勾选 Save a local copy"
        keys = {"P2.1", "P3.1"}
        for stated, wrong in ((checked, "P2.1"), (unchecked, "P3.1")):
            with self.subTest(stated=stated):
                conflicts = printed_choice_conflicts(stated + "。接下来怎么处理？", [stated], originals, keys)
                self.assertEqual(set(conflicts), {wrong})
        self.assertFalse(printed_choice_conflicts(checked + "。如果取消勾选呢？", [checked], originals, keys))
        self.assertFalse(printed_choice_conflicts(checked, [], originals, keys))
        self.assertFalse(printed_choice_conflicts(checked, [checked],
                                                 [{"original": originals[0]["original"][:-1]}], keys))

    def test_unfinished_sentence_cannot_be_the_only_evidence_for_an_answer(self):
        question = "怎样保存可长期使用的副本？"
        partial = "To keep a permanent copy,"
        for text in (partial, partial + " export the file to a local folder."):
            with self.subTest(text=text):
                row = source(1, "", text, 2)
                catalog = Catalog([row], {question: [row]})

                def reply(payload, call):
                    if call == 1:
                        key = proof(payload, partial)
                        return decision("COMPLETE", [{"answer": "导出到本地文件夹。", "proof": [key]}])
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

                result = ParentReader().ask(catalog, Client(reply), question, "guide")
                group, = result["groups"]
                self.assertEqual(group["completeness"], "PARTIAL" if text == partial else "COMPLETE")
                self.assertEqual(group["items"][0]["snippet"], text)
                self.assertEqual(result["reader"]["model_calls"], 2)

    def test_page_edge_note_must_be_kept_in_the_reviewed_proof(self):
        action = source(1, "", "Select Export to save a copy.", 4, line_start=43, line_end=43)
        folio = source(2, "", "4", 4, line_start=44, line_end=44)
        note = source(3, "", "Service guide\nNOTE: This action requires local storage",
                      4, pages=[4, 5], line_start=45, line_end=2)
        tail = source(4, "", "and an active profile.", 5, line_start=3, line_end=3)
        question = "导出副本需要什么条件？"

        for first_keeps, review_keeps in ((False, True), (True, False), (True, True)):
            with self.subTest(first_keeps=first_keeps, review_keeps=review_keeps):
                catalog = Catalog([action, folio, note, tail], {question: [action]})

                def respond(payload, call):
                    body = proof(payload, "Select Export")
                    anchors = [proof(payload, text) for text in ("NOTE: This action", "and an active profile")]
                    if call == 1:
                        return decision("COMPLETE", [{"answer": "导出副本。",
                                                      "proof": [body, *anchors] if first_keeps else [body]}])
                    self.assertTrue(set(anchors).issubset(payload["candidate_proofs"]["A1"]))
                    self.assertNotIn(proof(payload, "Service guide"), payload["candidate_proofs"]["A1"])
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": "",
                            "bindings": {"A1": {"kind": "RULE", "facts": [],
                                                "proof": [body, *anchors] if review_keeps else [body]}}}

                result = ParentReader(condition_witnesses=True).ask(catalog, Client(respond), question)
                group = result["groups"][0]
                self.assertEqual(group["completeness"], "COMPLETE" if first_keeps and review_keeps else "PARTIAL")
                verify_group_locations(group, catalog)
                if review_keeps:
                    quotes = [span["quote"] for item in group["items"] for span in item["segments"]]
                    self.assertIn("NOTE: This action requires local storage", quotes)
                    self.assertIn("and an active profile.", quotes)
                    self.assertFalse(any("Service guide" in quote for quote in quotes))
                    if not first_keeps:
                        self.assertIn("原文附注", group["missing_note"])
                else:
                    self.assertIn("第 5 页", group["missing_note"])

    def test_packing_retains_a_relevant_passage_on_another_page_of_a_long_section(self):
        first = source(1, "", "The service is available after activation.", 10)
        middle = source(2, "", "General procedures. " * 40, 11)
        last = source(3, "", "A replacement requires a new authorization.", 15)
        section = ParentBlock((first, middle, last))
        catalog = Catalog([first, middle, last], {})
        index = ParentIndex(catalog)
        index.parents = {row["article_id"]: section for row in section.rows}
        index.titles["guide"] = "手册"

        def fits(instruction, payload):
            used = sum(len(text) for block in payload["sources"] for span in block["original"] for text in span.values())
            return used < 120

        packet = _pack_initial(index, [(section, first)], "什么时候可以更换？", {}, fits, hits=(first, last))
        self.assertEqual([row["page"] for row, _ in packet.aliases.values()], [10, 15])
        self.assertTrue(all(not block.whole for block in packet.blocks))

    def test_completion_requires_the_original_continuation_of_a_cited_sentence(self):
        question = "临时输出在原始数据移动后会怎么样？"
        beginning = source(1, "第1条", "The temporary output continues to depend on",
                           4, line_start=19, line_end=19)
        for continuation, same_sentence in (("the original input files.", True), ("Temporary output.", False)):
            ending = source(2, "第1条", continuation, 5, line_start=2, line_end=2)
            catalog = Catalog([beginning, ending], {question: [beginning]})
            for cite_ending in (False, True):
                with self.subTest(continuation=continuation, cite_ending=cite_ending):
                    def reply(payload, call):
                        if call == 1:
                            keys = [proof(payload, "continues to depend on")]
                            if cite_ending:
                                keys.append(proof(payload, continuation))
                            return decision("COMPLETE", [{"answer": "取决于原始文件。", "proof": keys}])
                        return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

                    answer = ParentReader().ask(catalog, Client(reply), question, "guide")
                    group, = answer["groups"]
                    if same_sentence and not cite_ending:
                        self.assertEqual(group["completeness"], "PARTIAL")
                        self.assertIn("第 5 页还有续文", answer["notice"])
                        self.assertIn(ending["article_id"], {row["article_id"] for row in answer["review_passages"]})
                    else:
                        self.assertEqual(group["completeness"], "COMPLETE")
                    verify_group_locations(group, catalog)

    def test_unlabeled_pdf_range_does_not_certify_the_table_column(self):
        question = "填写的覆盖范围是多少？"
        for text, status in (("4~8", "PARTIAL"), ("覆盖范围为4~8毫米。", "COMPLETE")):
            with self.subTest(text=text):
                row = source(1, "第1条", text, 4)
                catalog = Catalog([row], {question: [row]})

                def reply(payload, call):
                    if call == 1:
                        return decision("COMPLETE", [{"answer": "4~8毫米。", "proof": [proof(payload, "4~8")]}])
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

                answer = ParentReader().ask(catalog, Client(reply), question, "guide")
                group, = answer["groups"]
                self.assertEqual(group["completeness"], status)
                if status == "PARTIAL":
                    self.assertIn("单位或表头", answer["notice"])
                verify_group_locations(group, catalog)

    def test_reviewed_list_item_retains_its_printed_applicability(self):
        question = "我是早班收件员，先要录入什么？"
        parts = ["早班收件员须完成下列核对：", "1", "录入上一班的交接号。", "2", "检查记录盖章。"]
        rows = [source(i, "第1条", text, 4, line_start=i, line_end=i)
                for i, text in enumerate(parts, 1)]
        catalog = Catalog(rows, {question: [rows[2]]})
        for retain in (False, True):
            with self.subTest(retain=retain):
                selected = {}

                def reply(payload, call):
                    if call == 1:
                        selected["item"] = proof(payload, "录入上一班")
                        selected["scope"] = proof(payload, "早班收件员须完成")
                        return decision("COMPLETE", [{"answer": "录入交接号。", "proof": [selected["item"]]}])
                    self.assertEqual(payload["candidate_proofs"]["A1"], [selected["scope"], selected["item"]])
                    cited = [selected["scope"], selected["item"]] if retain else [selected["item"]]
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": "",
                            "bindings": {"A1": {"kind": "RULE", "facts": [], "proof": cited}}}

                result = ParentReader(condition_witnesses=True).ask(catalog, Client(reply), question, "guide")
                group, = result["groups"]
                self.assertEqual(group["completeness"], "COMPLETE" if retain else "PARTIAL")
                if retain:
                    self.assertIn(parts[0], [item["snippet"] for item in group["items"]])
                else:
                    self.assertIn("适用对象", result["notice"])
                verify_group_locations(group, catalog)

    def test_separate_number_keeps_the_source_scope_and_reveals_a_missing_list_title(self):
        question = "早班收件时要录入什么？"
        for parts, lines, status in (
            (["2.4.1", "早班收件有以下规定：", "录入上一班的交接号。"], [1, 2, 3], "COMPLETE"),
            (["2.4.1", "1", "录入上一班的交接号。", "2", "检查记录盖章。"], [1, 2, 3, 4, 5], "PARTIAL"),
            (["2.4.1", "1", "录入上一班的交接号。", "2", "检查记录盖章。"], [1, 3, 4, 5, 6], "PARTIAL"),
        ):
            with self.subTest(lines=lines, status=status):
                rows = [source(n, "", text, 4, line_start=n, line_end=n) for n, text in zip(lines, parts, strict=True)]
                selected = {}

                def reply(payload, call):
                    if call == 1:
                        selected["item"] = proof(payload, "录入上一班")
                        if status == "COMPLETE":
                            selected["scope"] = proof(payload, "早班收件有以下规定")
                        return decision("COMPLETE", [{"answer": "录入交接号。", "proof": [selected["item"]]}])
                    if status == "COMPLETE":
                        self.assertEqual(payload["draft"]["A1"]["proof"], [selected["scope"], selected["item"]])
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

                catalog = Catalog(rows, {question: [rows[2]]})
                answer = ParentReader().ask(catalog, Client(reply), question, "guide")
                group, = answer["groups"]
                self.assertEqual(group["completeness"], status)
                verify_group_locations(group, catalog)

    def test_identical_answer_with_the_same_source_cannot_count_twice(self):
        usb = source(1, "第1条", "U盘不能用连接线直接读取。", 3)
        question = "SD 卡和 U 盘都能用连接线直接读吗？"
        catalog = Catalog([usb], {question: [usb]})

        def reply(payload, call):
            if call == 1:
                answer = {"answer": "不能", "proof": [proof(payload, "U盘不能")]}
                return decision("COMPLETE", [answer, answer])
            self.assertEqual(list(payload["draft"]), ["A1"])
            return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

        result = ParentReader().ask(catalog, Client(reply), question, "guide")
        group, = result["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertEqual(len(group["items"]), 1)
        self.assertEqual(result["reader"]["model_calls"], 2)

    def test_a_reviewed_general_rule_does_not_prove_an_explicit_version(self):
        question = "升级前的 v2.7.1 可以导出运行记录吗？"
        general = source(1, "第1条", "在文件菜单可以导出运行记录。", 3, chapter="功能介绍")
        exception = source(2, "第2条", "v2.7.1 的运行记录只可在本机查看。", 9, chapter="适用版本")

        for has_version, cite_version in ((True, True), (True, False), (False, False)):
            with self.subTest(has_version=has_version, cite_version=cite_version):
                rows = [general, exception] if has_version else [general]
                searches = {question: [general], ("v2.7.1",): [exception] if has_version else []}

                def reply(payload, call):
                    if call == 1:
                        if has_version:
                            self.assertEqual(payload["sources"][0]["section"], "适用版本")
                        target = "只可在本机查看" if cite_version else "文件菜单"
                        return decision("COMPLETE", [{"answer": "查到相关规定。", "proof": [proof(payload, target)]}])
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

                result = ParentReader().ask(Catalog(rows, searches), Client(reply), question, "guide")
                group, = result["groups"]
                self.assertEqual(group["completeness"], "COMPLETE" if cite_version else "PARTIAL")
                if not cite_version:
                    self.assertIn("所问版本", group["missing_note"])

    def test_incomplete_model_response_can_recover_originals_without_certifying_an_answer(self):
        question = "同一组有标记的录像怎么自动收集？"
        first = source(1, "第1条", "在当前窗口列出全部历史录像。", 2, chapter="基础查看")
        found = source(2, "第2条", "启用后依据登记标签自动更新成员。", 9, chapter="分组索引")
        catalog = Catalog([first, found], {question: [first], "登记标签": [found]})

        def reply(payload, call):
            if call == 1:
                return None
            self.assertEqual(payload["sources"], [])
            key = next(k for doc in payload["directory"] for k, (title, _) in doc["sections"].items()
                       if title == "分组索引")
            return {"section": key, "lookup": "登记标签"}

        result = ParentReader().ask(catalog, Client(reply), question, "guide")
        self.assertEqual(result["reader"]["model_calls"], 2)
        self.assertTrue(result["reader"]["expanded"])
        self.assertEqual(result["groups"], [])
        self.assertIn(found["article_id"], {row["article_id"] for row in result["review_passages"]})

    def test_single_request_cannot_guarantee_the_outcome_with_an_unchecked_fact(self):
        row = source(1, "第1条", "启用写入时，端口才接收同步任务。", 4)
        for question, expected in (
            ("我还没核对是只读，还是启用了写入。能保证端口会接收同步任务吗？", "PARTIAL"),
            ("暂未查明端口有没有启用写入。能保证它会接收同步任务吗？", "PARTIAL"),
            ("还没查过设备有没有开通写入权限。能保证端口会接收同步任务吗？", "PARTIAL"),
            ("是否启用仍有待核验。能保证端口会接收同步任务吗？", "PARTIAL"),
            ("手册在哪说明启用写入时端口会接收什么？我尚未确认这次是否开了写入。", "COMPLETE"),
        ):
            with self.subTest(question=question):
                catalog = Catalog([row], {question: [row]})

                def reply(payload, call):
                    if call == 1:
                        return decision("COMPLETE", [{"answer": "端口会接收同步任务。", "proof": [proof(payload, "启用写入")]}])
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

                group, = ParentReader().ask(catalog, Client(reply), question, "guide")["groups"]
                self.assertEqual(group["completeness"], expected)

    def test_mandatory_local_section_reference_is_not_complete_without_the_target(self):
        question = "登记后该怎么确定保管期限？"
        for cue, expected in (("应参照", "PARTIAL"), ("须执行", "PARTIAL"), ("可参见", "COMPLETE")):
            with self.subTest(cue=cue):
                row = source(1, "第1条", f"登记后保管期限{cue}第4.2节规定。", 4)
                catalog = Catalog([row], {question: [row]})

                def reply(payload, call):
                    if call == 1:
                        return decision("COMPLETE", [{"answer": "按4.2节。", "proof": [proof(payload, row["text"])]}])
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

                result = ParentReader().ask(catalog, Client(reply), question, "guide")
                self.assertEqual(result["groups"][0]["completeness"], expected)
                if expected == "PARTIAL":
                    self.assertIn("4.2", result["notice"])

    def test_an_otherwise_sentence_travels_with_its_condition(self):
        row = source(1, "第1条", "机身进入等待状态才允许更换附件。否则，需要先暂停。", 4)
        question = "如果还在运行中，可以直接换附件吗？"
        catalog = Catalog([row], {question: [row]})

        def reply(payload, call):
            condition = proof(payload, "等待状态")
            outcome = proof(payload, "否则")
            if call == 1:
                return decision("COMPLETE", [{"answer": "先暂停。", "proof": [outcome]}])
            self.assertEqual(payload["draft"]["A1"], {"proof": [condition, outcome]})
            return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

        result = ParentReader().ask(catalog, Client(reply), question, "guide")
        group, = result["groups"]
        self.assertEqual(group["completeness"], "COMPLETE")
        self.assertEqual(len(group["items"][0]["segments"]), 2)
        verify_group_locations(group, catalog)

    def test_separate_requests_with_a_declared_unknown_cannot_certify_the_current_case(self):
        question = "局部加热时我没核对传感器有没有装好，这次能启动吗？整体保温设置的默认值是多少？"
        heating = source(1, "第1条", "只有传感器装好，局部加热才能启动。", 4, chapter="运行 / 局部加热")
        warm = source(2, "第2条", "整体保温的默认设置为25°C。", 9, chapter="运行 / 整体保温设置")
        catalog = Catalog([heating, warm], {question: [heating, warm]})

        def reply(payload, call):
            if call == 1:
                return decision("COMPLETE", [
                    {"answer": "能启动。", "request": "Q1", "proof": [proof(payload, "局部加热才能")]},
                    {"answer": "25°C。", "request": "Q2", "proof": [proof(payload, "25°C")]},
                ])
            return {"status": "COMPLETE", "supported": ["A1", "A2"], "missing": "", "separate": True}

        result = ParentReader(section_requests=True).ask(catalog, Client(reply), question, "guide")
        self.assertEqual(result["groups"][0]["completeness"], "PARTIAL")
        self.assertIn("未核实", result["notice"])

    def test_separate_requests_require_each_operation_and_the_same_version(self):
        question = "图像裁剪的默认边距是多少？边缘增强的预设强度是多少？"
        trim = source(1, "第1条", "裁剪默认边距为5毫米。", 7, chapter="影像操作 / 图像裁剪设置")
        sharpen = source(2, "第2条", "增强预设强度是50%。", 9, chapter="影像操作 / 边缘增强设置")
        for separate, cited, expected in ((True, sharpen, "COMPLETE"), (False, sharpen, "PARTIAL"),
                                          (True, trim, "PARTIAL"),
                                          (True, {**sharpen, "snapshot_id": "other"}, "PARTIAL")):
            with self.subTest(separate=separate, cited=cited["snapshot_id"], expected=expected):
                second_origin = sharpen if cited is trim else cited
                catalog = Catalog([trim, second_origin], {question: [trim, second_origin]})

                def reply(payload, call):
                    self.assertEqual(payload["requests"]["Q1"], ["图像裁剪的默认边距是多少？", trim["chapter"]])
                    if call == 2:
                        self.assertEqual(payload["draft"]["A2"]["request"], "Q2")
                        return {"status": "COMPLETE", "supported": ["A1", "A2"], "missing": "",
                                "separate": separate}
                    return decision("COMPLETE", [
                        {"answer": "5 毫米", "proof": [proof(payload, trim["text"])], "request": "Q1"},
                        {"answer": "50%", "proof": [proof(payload, cited["text"])], "request": "Q2"},
                    ])

                result = ParentReader(section_requests=True).ask(catalog, Client(reply), question, "guide")
                group, = result["groups"]
                self.assertEqual(group["completeness"], expected)
                self.assertEqual(result["reader"]["model_calls"], 2)
                verify_group_locations(group, catalog)

    def test_complete_answer_keeps_the_printed_feature_prerequisite(self):
        scope = source(1, "第1条", "如果设备配备远程读数模块，机身会有对应的标贴。", 4, chapter="远程读数")
        instruction = source(2, "第1条", "出厂时默认开启远程读数。", 4, chapter="远程读数")
        for include_scope in (False, True):
            with self.subTest(include_scope=include_scope):
                question = ("已确认设备有远程读数模块，默认会开启吗？" if include_scope
                            else "不知道设备有没有远程读数模块，可以当成默认开启吗？")
                catalog = Catalog([scope, instruction], {question: [instruction]})

                def reply(payload, call):
                    if call == 2:
                        return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}
                    keys = [proof(payload, instruction["text"])]
                    if include_scope:
                        keys.insert(0, proof(payload, scope["text"]))
                    return decision("COMPLETE", [{"answer": "默认开启。", "proof": keys}])

                result = ParentReader().ask(catalog, Client(reply), question, "guide")
                group, = result["groups"]
                self.assertEqual(group["completeness"], "COMPLETE" if include_scope else "PARTIAL")
                if not include_scope:
                    self.assertIn("适用条件", group["missing_note"])
                    self.assertIn(scope["article_id"], {row["article_id"] for row in result["review_passages"]})
                verify_group_locations(group, catalog)

    def test_reused_sentence_needs_an_applicability_witness_in_a_combined_answer(self):
        question = "常温存货登记可暂存吗？冷藏货品申报要填哪些字段？"
        shared = "必须填写工单号与货物批次号。"
        room = source(1, "第1条", "常温库登记可暂存。冷藏库申报字段见第2条。" + shared, 4,
                      chapter="入库作业 / 常温库登记")
        chilled = source(2, "第2条", "冷藏库申报按下列字段填报。" + shared, 5,
                         chapter="入库作业 / 冷藏库申报")
        heading = source(3, "第2条", "冷藏库申报", 5, chapter=chilled["chapter"], kind="heading")

        class ReferencedCatalog(Catalog):
            def related(self, article_id, limit):
                if article_id == room["article_id"]:
                    return [{**chilled, "link_type": "reference"}]
                return []

        catalog = ReferencedCatalog([room, heading, chilled], {question: [room, chilled]})
        for scope_proved in (False, True):
            with self.subTest(scope_proved=scope_proved):
                def reply(payload, call):
                    if call == 2:
                        return {"status": "COMPLETE", "supported": ["A1", "A2"], "missing": ""}
                    required = [next(k for block in payload["sources"]
                                     if block["section"].endswith("冷藏库申报" if scope_proved else "常温库登记")
                                     for part in block["original"] for k, text in part.items() if text == shared)]
                    if scope_proved:
                        required.insert(0, proof(payload, "冷藏库申报按下列字段"))
                    return decision("COMPLETE", [
                        {"answer": "可以暂存。", "proof": [proof(payload, "常温库登记可暂存")]},
                        {"answer": shared, "proof": required},
                    ])

                result = ParentReader().ask(catalog, Client(reply), question, "guide")
                group, = result["groups"]
                self.assertEqual(group["completeness"], "COMPLETE" if scope_proved else "PARTIAL")
                if not scope_proved:
                    self.assertIn("同一句原文", group["missing_note"])
                    self.assertIn(chilled["article_id"], {row["article_id"] for row in result["review_passages"]})
                verify_group_locations(group, catalog)

    def test_exact_numbered_label_keeps_its_own_table_row_and_header(self):
        question = "手头是 ＡＣ５０－Ｌ，四轨同时记录时能保存多少？"
        header = source(1, "", "型号 | 单轨 | 四轨", 5, kind="table_header",
                        table={"id": "types", "columns": ["型号", "单轨", "四轨"]})
        normal = source(2, "", "AC50 | 20 M | 20 M", 5, kind="table_row",
                        table={"id": "types", "cells": ["AC50", "20 M", "20 M"]})
        limited = source(3, "", "AC50-L | 10 M | 5 M", 5, kind="table_row",
                         table={"id": "types", "cells": ["AC50-L", "10 M", "5 M"]})
        catalog = Catalog([header, normal, limited], {question: [header, normal]})
        index = ParentIndex(catalog)
        index.load("guide")
        self.assertEqual(index.exact_table_hits(question), [limited])
        self.assertEqual(index.exact_table_hits("我查 AC50 的容量"), [normal])
        self.assertEqual(index.exact_table_hits("容量是多少"), [])
        packet, _ = _initial_packet(index, index.blocks([header, normal], question), question, [header, normal],
                                    lambda _, payload: len(payload["sources"][0]["original"]) <= 2)
        self.assertEqual([row["article_id"] for row, _ in packet.aliases.values()],
                         [header["article_id"], limited["article_id"]])

    def test_named_table_claim_cannot_cite_a_neighbouring_variant(self):
        columns = ["型号", "四轨"]
        header = source(1, "", "型号 | 四轨", 5, kind="table_header",
                        table={"id": "types", "columns": columns})
        normal = source(2, "", "AC50 | 20 M", 5, kind="table_row",
                        table={"id": "types", "columns": columns, "cells": ["AC50", "20 M"]})
        limited = source(3, "", "AC50-L | 5 M", 5, kind="table_row",
                         table={"id": "types", "columns": columns, "cells": ["AC50-L", "5 M"]})
        for question, permitted, completeness in (
                ("AC50-L 四轨记录长度？", ["A2"], "PARTIAL"),
                ("分别查 AC50 和 AC50-L 的四轨记录长度", ["A1", "A2"], "COMPLETE")):
            with self.subTest(question=question):
                def reply(payload, call):
                    if call == 1:
                        return decision("COMPLETE", [
                            {"answer": "20 M", "proof": [proof(payload, "AC50 |")]},
                            {"answer": "5 M", "proof": [proof(payload, "AC50-L |")]},
                        ])
                    self.assertEqual(list(payload["draft"]), permitted)
                    return {"status": "COMPLETE", "supported": permitted, "missing": ""}
                catalog = Catalog([header, normal, limited], {question: [normal]})
                result = ParentReader().ask(catalog, Client(reply), question, "guide")
                group, = result["groups"]
                self.assertEqual(group["completeness"], completeness)
                preview = result["review_passages"][0]
                expected_preview = limited if permitted == ["A2"] else normal
                self.assertEqual(preview["article_id"], expected_preview["article_id"])
                self.assertEqual([item["article_id"] for item in group["items"]],
                                 ([limited["article_id"]] if permitted == ["A2"]
                                  else [normal["article_id"], limited["article_id"]]))

    def test_list_item_keeps_its_printed_applicability_sentence(self):
        question = "出现故障后还会计数吗？"
        row = source(1, "第1条", "发生下列情况将停止计数：存储已满；出现故障；用户结束。恢复后重新计数。", 2)
        catalog = Catalog([row], {question: [row]})
        def reply(payload, call):
            if call == 1:
                keys = [proof(payload, "出现故障；"), proof(payload, "恢复后重新计数")]
                return decision("COMPLETE", [{"answer": "发生故障即停止，恢复后继续。", "proof": keys}])
            draft = payload["draft"]["A1"]
            self.assertIn("停止", draft["answer"])
            self.assertEqual(draft["proof"], [proof(payload, "将停止计数："), proof(payload, "出现故障；"),
                                              proof(payload, "恢复后重新计数")])
            return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}
        result = ParentReader().ask(catalog, Client(reply), question, "guide")
        group, = result["groups"]
        self.assertEqual(group["completeness"], "COMPLETE")
        self.assertEqual(group["items"][0]["segments"][0]["quote"], "发生下列情况将停止计数：存储已满；")
        verify_group_locations(group, catalog)

    def test_budget_counts_the_exact_prompt_passed_to_the_model(self):
        row = source(1, "第1条", "登记后十日内处理。", 2)
        reader = ParentReader()
        counted = set()

        def count(text):
            counted.add(text)
            if force_compact and '"question": "' in text:
                return 8192
            return len(text)

        reader.count = count

        class CheckedClient(Client):
            def generate(self, prompt, **options):
                test.assertIn(prompt, counted)
                test.assertEqual('"question": "' not in prompt, force_compact)
                return super().generate(prompt, **options)

        def reply(payload, call):
            if call == 1:
                return decision("COMPLETE", [{"answer": "登记后十日内处理。", "proof": [proof(payload, "登记后")]}])
            return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

        test = self
        for force_compact in (False, True):
            with self.subTest(force_compact=force_compact):
                result = reader.ask(Catalog([row], {"多久处理": [row]}), CheckedClient(reply), "多久处理", "guide")
                self.assertEqual(result["groups"][0]["completeness"], "COMPLETE")

    def test_complete_numbered_proof_keeps_the_condition_and_its_continuation(self):
        question = "中途能怎么操作？"
        condition = source(1, "2）", "2）等待设备完成处理后", 4, line_start=4, line_end=4)
        action = source(2, "2）", "才允许停止监测；", 4, line_start=6, line_end=6)
        other = source(3, "3）", "3）每班应检查状态。", 4, line_start=7, line_end=7)
        catalog = Catalog([condition, action, other], {question: [condition]})
        for parts, expected in ((["完成处理"], "PARTIAL"),
                                (["停止监测"], "PARTIAL"),
                                (["完成处理", "停止监测"], "COMPLETE")):
            with self.subTest(parts=parts):
                def reply(payload, call):
                    if call == 1:
                        return decision("COMPLETE", [{"answer": "应等处理完成才停监测。",
                                                      "proof": [proof(payload, text) for text in parts]}])
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}
                result = ParentReader().ask(catalog, Client(reply), question, "guide")
                self.assertEqual(result["groups"][0]["completeness"], expected)
                if expected == "PARTIAL":
                    self.assertIn("续句未引用", result["notice"])

    def test_parent_keeps_exception_on_next_page_and_publishes_exact_offsets(self):
        lead = source(1, "第1条", "登记后十日内处理。", 3)
        exception = source(2, "第1条", "外部检测所用时间不计入期限。", 4)
        other = source(3, "第2条", "可申请复制凭证。", 4)
        catalog = Catalog([lead, exception, other], {"多久办理": [lead]})
        def reply(payload, call):
            if call == 1:
                return decision("COMPLETE", [{"answer": "十日内办理，检测所用时间扣除。",
                                              "proof": [proof(payload, part) for part in ("登记后", "检测所用")]}])
            return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}
        client, previews = Client(reply), []
        def rerank(question, passages):
            self.assertEqual(len(previews), 1)
            return [1.0] * len(passages)
        answer = ParentReader(reranker=rerank).ask(catalog, client, "多久办理", "guide", preview=previews.append)
        group, = answer["groups"]
        self.assertEqual(group["completeness"], "COMPLETE")
        self.assertEqual([r["pdf_page_start"] for r in group["items"]], [3, 4])
        self.assertEqual(group["steps"][0]["text"], lead["text"] + "\n" + exception["text"])
        self.assertNotIn("检测所用时间扣除", group["summary"]["text"])
        self.assertEqual(answer["reader"]["model_calls"], 2)
        self.assertTrue(answer["reader"]["independent_review"])
        self.assertEqual(previews[0]["groups"], [])
        self.assertEqual(len(previews[0]["evidence_blocks"][lead["article_id"]]["rows"]), 2)
        self.assertFalse(validate_answer_group(answer, set(catalog.rows)))
        verify_group_locations(group, catalog)

    def test_one_expansion_shows_originals_without_claiming_independent_review(self):
        first = source(1, "第1条", "收件时交回存根。", 3)
        next_rule = source(2, "第2条", "结案后由甲岗归档。", 15, chapter="留存")
        catalog = Catalog([first, next_rule], {"收件和收尾": [first], "归档": [next_rule]})
        def reply(payload, call):
            primary = {"answer": "交回存根。", "proof": [proof(payload, "交回存根")]}
            if call == 1:
                return decision("SEARCH", [primary], missing="缺归档规定。", lookup="归档")
            return decision("COMPLETE", [primary, {"answer": "一定由甲岗归档。", "proof": [proof(payload, "甲岗")]}])
        answer = ParentReader().ask(catalog, Client(reply), "收件和收尾", "guide")
        group, = answer["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertIn("同一情形", answer["notice"])
        self.assertEqual(answer["reader"], {"model_calls": 2, "expanded": True, "independent_review": False,
                                            "expanded_draft_claimed_complete": True})
        self.assertEqual([s["text"] for s in group["candidate_steps"]], ["收件时交回存根。", "结案后由甲岗归档。"])
        self.assertNotIn("verified_steps", group)
        self.assertEqual(catalog.queries, ["收件和收尾", "归档"])
        verify_group_locations(group, catalog)

    def test_expansion_without_new_evidence_spends_second_call_on_review(self):
        first = source(1, "第1条", "收件时交回存根。", 3)
        catalog = Catalog([first], {"收件和收尾": [first], "归档": []})

        def reply(payload, call):
            if call == 1:
                return decision("SEARCH", [{"answer": "交存根。", "proof": [proof(payload, "交回存根")]}],
                                missing="收尾", lookup="归档")
            self.assertEqual(list(payload["draft"]), ["A1"])
            self.assertNotIn("directory", payload)
            return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

        answer = ParentReader().ask(catalog, Client(reply), "收件和收尾", "guide")
        group, = answer["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertEqual(group["missing_note"], "尚缺“收尾”的直接原文依据。")
        self.assertTrue(answer["reader"]["independent_review"])
        self.assertEqual(answer["reader"]["model_calls"], 2)

    def test_local_digit_clause_brings_in_rule_outside_the_retrieved_pool(self):
        question = "入库后核对单由谁签发？"
        lead = source(1, "2.1.1", "２．１．１ 入库后应按本标准第６．２．３条核对。", 3, chapter="2 入库")
        rule = source(2, "６．２．３", "６．２．３ 核对单由保管组签发。", 38, chapter="6 附件手续 / 6.2 核对")
        follow = source(3, "６．２．３", "资料改正后方可签发。", 39, chapter=rule["chapter"])
        catalog = Catalog([lead, rule, follow], {question: [lead]})

        def reply(payload, call):
            if call == 1:
                return decision("COMPLETE", [{"answer": "保管组签发。", "proof": [
                    proof(payload, "入库后应按"),
                    proof(payload, "保管组签发"),
                    proof(payload, "资料改正后")]}])
            return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

        result = ParentReader().ask(catalog, Client(reply), question, "guide")
        group, = result["groups"]
        self.assertEqual(group["completeness"], "COMPLETE")
        self.assertEqual([i["pdf_page_start"] for i in group["items"]], [3, 38, 39])
        self.assertEqual(catalog.queries, [question])
        verify_group_locations(group, catalog)

    def test_chapter_qualified_applicability_links_only_the_named_local_clause(self):
        question = "加急申请由谁提交？"
        rule = source(1, "2.1.3", "2.1.3 同批补件可按加急办理。", 3, chapter="第2章范围")
        lead = source(2, "6.2.5", "6.2.5 对于适用本规则第 二 章２．１．３ 的补件，可由收件组提出。", 6,
                      chapter="第6章申请")
        for cited in ("第 二 章２．１．３", "第三章2.1.3"):
            with self.subTest(citation=cited):
                before = {**lead, "text": lead["text"].replace("第 二 章２．１．３", cited)}
                catalog = Catalog([rule, before], {question: [before]})

                def reply(payload, call):
                    if call == 1:
                        proofs = [proof(payload, "由收件组提出")]
                        if cited.startswith("第 二"):
                            proofs.append(proof(payload, "按加急办理"))
                            self.assertEqual(len(payload["references"]), 1)
                        else:
                            self.assertNotIn("references", payload)
                            self.assertNotIn("按加急办理", json.dumps(payload, ensure_ascii=False))
                        return decision("COMPLETE", [{"answer": "依照原文的加急条件由收件组提出。", "proof": proofs}])
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

                answer = ParentReader().ask(catalog, Client(reply), question, "guide")
                group, = answer["groups"]
                matches = cited.startswith("第 二")
                self.assertEqual([item["pdf_page_start"] for item in group["items"]], [6, 3] if matches else [6])
                self.assertEqual(group["completeness"], "COMPLETE" if matches else "PARTIAL")

    def test_local_direct_item_reference_preserves_the_applicable_item(self):
        question = "完成交接时要在哪里登记？"
        opening = source(1, "2.1.3", "2.1.3 交接情形分为以下两种：", 3, chapter="第2章交接")
        early = source(2, "2.1.3", "（1）收件前的现场交接。", 3, chapter=opening["chapter"])
        later = source(3, "2.1.3", "（2）收件后的远程交接。", 3, chapter=opening["chapter"])
        rule = source(4, "2.4.6", "2.4.6 属于本章２．１．３（２）规定情形的，使用线上登记。", 8,
                      chapter="第2章登记")
        for with_target in (True, False):
            with self.subTest(with_target=with_target):
                rows = [opening, early, *([later] if with_target else []), rule]
                catalog = Catalog(rows, {question: [rule]})

                def reply(payload, call):
                    if call == 1:
                        return decision("COMPLETE", [{"answer": "远程交接走线上登记。",
                                                     "proof": [proof(payload, "线上登记")]}])
                    draft = payload["draft"]["A1"]["proof"]
                    if with_target:
                        self.assertIn(proof(payload, "收件后的远程交接"), draft)
                        self.assertNotIn(proof(payload, "收件前的现场交接"), draft)
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

                answer = ParentReader().ask(catalog, Client(reply), question, "guide")
                group, = answer["groups"]
                self.assertEqual(group["completeness"], "COMPLETE" if with_target else "PARTIAL")
                actual = {item["article_id"] for item in group["items"]}
                self.assertEqual(later["article_id"] in actual, with_target)
                self.assertNotIn(early["article_id"], actual)

    def test_directive_remains_incomplete_when_cited_rule_is_absent(self):
        question = "入库后核对单如何签发？"
        lead = source(1, "2.1.1", "2.1.1 入库后，应符合本标准第6.2.3条的规定。", 3, chapter="2 入库")
        catalog = Catalog([lead], {question: [lead]})

        def reply(payload, call):
            if call == 1:
                return decision("COMPLETE", [{"answer": "按规定签发。", "proof": [proof(payload, "入库后")]}])
            return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

        result = ParentReader().ask(catalog, Client(reply), question, "guide")
        self.assertEqual(result["groups"][0]["completeness"], "PARTIAL")
        self.assertIn("6.2.3", result["notice"])

    def test_cited_directive_beyond_the_hit_automatically_fills_second_packet(self):
        question = "接下来还要提供什么？"
        lead = source(1, "2.1.1", "2.1.1 收件时发送回执。", 3, chapter="2 收件")
        directive = source(2, "2.1.1", "后续留存应按本标准第6.2.3条执行。", 4, chapter=lead["chapter"])
        rule = source(3, "6.2.3", "6.2.3 应提交验收记录及物品清单。", 36, chapter="6 归档")
        catalog = Catalog([lead, directive, rule], {question: [lead]})

        def reply(payload, call):
            first = {"answer": "先按留存规定执行。", "proof": [proof(payload, "后续留存")]}
            if call == 1:
                self.assertNotIn("应提交验收记录", json.dumps(payload, ensure_ascii=False))
                return decision("COMPLETE", [first])
            return decision("COMPLETE", [first, {"answer": "提交验收记录及物品清单。",
                                                 "proof": [proof(payload, "应提交验收记录")]}])

        result = ParentReader().ask(catalog, Client(reply), question, "guide")
        group, = result["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertTrue(result["reader"]["expanded"])
        self.assertFalse(result["reader"]["independent_review"])
        self.assertEqual(result["reader"]["model_calls"], 2)
        self.assertEqual(catalog.queries, [question])
        self.assertEqual([item["pdf_page_start"] for item in group["items"]], [4, 36])
        verify_group_locations(group, catalog)

    def test_authored_subitem_references_require_each_number_in_the_right_paragraph(self):
        question = "收件组应核对哪些原件？"
        with TemporaryDirectory() as folder:
            pdf = Path(folder) / "guide.pdf"
            with pymupdf.open() as doc:
                for _ in range(3):
                    doc.new_page()
                doc.set_toc([(1, "2 Intake", 1), (2, "2.1 Check", 1), (1, "6 Records", 2),
                             (2, "6.2 Documents", 2), (1, "Appendix", 3)])
                doc.save(pdf)
            original = {"original_file": str(pdf)}
            pieces = [
                ("", "2 Intake", 1), ("", "2.1 Check", 1),
                ("2.1.1", "2.1.1 收件组负责本手册第6.2.3条第2款中2）、4）项工作。", 1),
                ("", "6 Records", 2), ("", "6.2 Documents", 2),
                ("6.2.3", "6.2.3 核对工作按下列规定办理：", 2),
                ("1", "1 盘点记录。", 2), ("2）", "2）副本份数；", 2),
                ("2", "2 核对原件：", 2), ("1）", "1）台账页码；", 2),
                ("2）", "2）收据编号；", 2), ("3）", "3）柜位名称；", 2),
                ("4）", "4）信封封条：", 2), ("（2）", "（2）封条应完好。", 2),
                ("3", "3 复查交接。", 2), ("", "Appendix", 3),
            ]
            rows = [source(i, number, text, page, **original)
                    for i, (number, text, page) in enumerate(pieces, 1)]
            catalog = Catalog(rows, {question: [rows[2], rows[10], rows[12]]})
            index = ParentIndex(catalog)
            index.load("guide")
            references = list(index.cited_numbered(rows[2], rows[2]["text"]))
            self.assertEqual(references, [("6.2.3 第2款 第2项", True, (rows[10],)),
                                          ("6.2.3 第2款 第4项", True, tuple(rows[12:14]))])
            paragraph_range = "应按本手册第6.2.3条2至3款执行。"
            self.assertEqual(list(index.cited_numbered(rows[2], paragraph_range)),
                             [("6.2.3 第2款", True, tuple(rows[8:14])), ("6.2.3 第3款", True, (rows[14],))])
            interval = "应按本手册第6.2.3条第2款第2项至第4项执行。"
            self.assertEqual(list(index.cited_numbered(rows[2], interval)), [("6.2.3 第2款所引各项", True, ())])

            def query(active, *asked):
                def reply(payload, call):
                    if call == 1:
                        origin = proof(payload, "收件组负责")
                        link = next(link for link in payload["references"] if link["from"] == origin)
                        self.assertIn(proof(payload, "收据编号").split(".")[0], link["to"])
                        self.assertNotIn(proof(payload, "副本份数").split(".")[0], link["to"])
                        return decision("COMPLETE", [{"answer": "核对原件。", "proof": [
                            origin, *(proof(payload, text) for text in asked)]}])
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

                return ParentReader().ask(active, Client(reply), question, "guide")

            with_deleted_item = Catalog([*rows[:12], *rows[14:]], {question: [rows[2], rows[10]]})
            with_gap = query(with_deleted_item, "收据编号", "台账页码")
            self.assertEqual(with_gap["groups"][0]["completeness"], "PARTIAL")
            self.assertIn("第4项", with_gap["notice"])
            self.assertIn("当前版本没有找到", with_gap["notice"])
            complete = query(catalog, "收据编号", "台账页码")
            group, = complete["groups"]
            self.assertEqual(group["completeness"], "COMPLETE")
            display = " ".join(step["text"] for step in group["steps"])
            self.assertIn("封条应完好", display)
            self.assertNotIn("台账页码", display)
            verify_group_locations(group, catalog)

    def test_wrapped_qualifier_requires_two_adjacent_original_lines(self):
        lead = source(1, "1.", "按本规程第3.2.1条", 8, line_start=9, line_end=9)
        tail = source(2, "2", "2 至 4 款的规定进行核查。", 8, line_start=10, line_end=10)
        index = ParentIndex(Catalog([lead, tail], {}))
        block = ParentBlock((lead, tail))
        index.parents[lead["article_id"]] = block
        self.assertEqual(index.reference_continuation(lead, lead["text"]), (tail, tail["text"]))
        separate = {**tail, "line_start": 11, "line_end": 11}
        index.parents[lead["article_id"]] = ParentBlock((lead, separate))
        self.assertIsNone(index.reference_continuation(lead, lead["text"]))

    def test_split_printed_number_follows_its_own_rule_and_remains_in_the_original(self):
        with TemporaryDirectory() as folder:
            pdf = Path(folder) / "guide.pdf"
            with pymupdf.open() as doc:
                for _ in range(3):
                    doc.new_page()
                doc.set_toc([(1, "1 核对", 1), (1, "6 验收", 2), (2, "6.2 交接", 2),
                             (3, "6.2.4 交接记录应交轮值组。", 2), (3, "6.2.5 保存期限", 2)])
                doc.save(pdf)
            original = {"original_file": str(pdf)}
            lead = source(1, "", "入库应参照第6.2节规定。", 1, **original)
            previous = source(2, "", "下一班不接收复印件。\n6.2.4", 2, line_start=8, line_end=9, **original)
            target = source(3, "", "交接记录应交轮值组。", 2, line_start=10, line_end=10, **original)
            for variant, left, right in (
                ("outline and adjacent lines", previous, target),
                ("value at the end of an unfinished sentence", {**previous, "text": "设备版本为\n6.2.4"}, target),
                ("text skips a line", previous, {**target, "line_start": 11, "line_end": 11}),
                ("different printed title", previous, {**target, "text": "交接记录应交复查组。"}),
                ("different release", previous, {**target, "snapshot_id": "other"}),
            ):
                with self.subTest(variant=variant):
                    index = ParentIndex(Catalog([lead, left, right], {}))
                    index.load("guide")
                    packet = Packet.build([index.parents[left["article_id"]]], index)
                    if variant == "outline and adjacent lines":
                        self.assertEqual(list(index.cited_numbered(lead, lead["text"])), [("6.2", True, (right,))])
                        self.assertNotIn("6.2.4", json.dumps(packet.original, ensure_ascii=False))
                        _, original_text, start, end = packet.spans["P1.1"]
                        self.assertEqual(original_text, previous["text"])
                        self.assertEqual(original_text[start:end], "下一班不接收复印件。")
                    else:
                        self.assertEqual(list(index.cited_numbered(lead, lead["text"])), [("6.2", True, ())])
                        self.assertIn("6.2.4", json.dumps(packet.original, ensure_ascii=False))

    def test_review_gets_the_author_link_from_the_named_scenario(self):
        question = "侧向临时支承使用的紧固件，装上以后要做什么？"
        branch = source(1, "2.1.1", "2.1.1 紧固件应按本手册第6节核验。", 1, chapter="2 侧向临时支承")
        other = source(2, "2.2.1", "2.2.1 装置紧固件应按本手册第6节核验。", 2, chapter="3 全封闭支承")
        rule = source(3, "6.1.1", "6.1.1 安装后进行紧固件抽查。", 4, chapter="6 常规检查")
        catalog = Catalog([branch, other, rule], {question: [branch, other, rule]})

        def reply(payload, call):
            linked = proof(payload, "2.1.1 紧固件应按")
            finish = proof(payload, "进行紧固件抽查")
            if call == 1:
                return decision("COMPLETE", [{"answer": "装上以后抽查。", "proof": [finish]}])
            self.assertEqual(payload["draft"], {"A1": {"proof": [linked, finish]}})
            return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

        group, = ParentReader().ask(catalog, Client(reply), question, "guide")["groups"]
        self.assertEqual(group["completeness"], "COMPLETE")
        self.assertEqual([item["pdf_page_start"] for item in group["items"]], [1, 4])
        verify_group_locations(group, catalog)

    def test_numbered_links_do_not_choose_between_repeated_labels_or_named_external_guides(self):
        lead = source(1, "1.1.1", "1.1.1 参见第3.2节。另参见《甲指南》第5.2节。详见附录B。", 2,
                      chapter="1 正文")
        body = source(2, "", "正文中的复核办法。", 10, chapter="3 审核 / 3.2 复核")
        copy = source(3, "", "附录中的演练做法。", 20, chapter="附录 A 演练 / 3.2 复核")
        unrelated = source(4, "", "本手册的恢复说明。", 23, chapter="5 处置 / 5.2 恢复")
        appendix = source(5, "", "补充记录使用专用表。", 30, chapter="附录 B 补充记录")
        index = ParentIndex(Catalog([lead, body, copy, unrelated, appendix], {}))
        index.load("guide")
        resolved = {label: rows for label, _, rows in index.cited_numbered(lead, lead["text"])}
        self.assertEqual(resolved, {"3.2": (), "附录B": (appendix,)})
        self.assertEqual([hit for _, hit in index.blocks([lead])], [lead, appendix])

    def test_numbered_body_uses_original_clause_and_keeps_its_numbered_items(self):
        with TemporaryDirectory() as folder:
            pdf = Path(folder) / "guide.pdf"
            with pymupdf.open() as doc:
                for _ in range(5):
                    doc.new_page()
                doc.set_toc([(1, "2 Intake", 1), (2, "2.1 Check", 1),
                             (1, "6 Records", 3), (2, "6.2 Signature", 3), (1, "Explanatory notes", 5)])
                doc.save(pdf)
            original = {"original_file": str(pdf)}
            rows = [
                source(1, "", "2 Intake", 1, kind="heading", **original),
                source(2, "", "2.1 Check", 1, kind="heading", **original),
                source(3, "2.1.1", "2.1.1 入库后应按本标准第6.2.3条核对。", 1, **original),
                source(4, "", "6 Records", 3, kind="heading", **original),
                source(5, "", "6.2 Signature", 3, kind="heading", **original),
                source(6, "6.2.3", "6.2.3 签发手续包括下列各项", 3, kind="heading", **original),
                source(7, "1", "1 应随附验收记录。", 3, **original),
                source(8, "2", "2 核对单由保管组签发。", 4, **original),
                source(9, "6.2.4", "6.2.4 另行归档。", 4, **original),
                source(10, "", "Explanatory notes", 5, kind="heading", **original),
                source(11, "6.2.3", "6.2.3 汇总该条的起草考虑。", 5, **original),
            ]
            index = ParentIndex(Catalog(rows, {}))
            index.load("guide")
            lead = rows[2]
            self.assertEqual(list(index.cited_numbered(lead, lead["text"])), [("6.2.3", True, tuple(rows[5:8]))])
            self.assertEqual(list(index.linked_numbered(lead, lead["text"], question="核对单由谁签发？")), [rows[7]])

    def test_running_title_joined_to_next_page_keeps_the_body_heading(self):
        rows = [
            source(1, "", "整理媒体及交付步骤", 8, line_start=7, line_end=7),
            source(2, "", "标记需导出的区域。", 8, line_start=8, line_end=8),
            source(3, "", "整理媒体及交付步骤\n选择自定义导出。", 8, pages=[8, 9],
                   line_start=22, line_end=2),
            source(4, "", "完成后保存任务。", 9, line_start=3, line_end=3),
            source(5, "", "媒体保存", 10, line_start=2, line_end=2),
        ]
        outline = [("交付 / 整理媒体及交付步骤", "整理媒体及交付步骤", 8),
                   ("交付 / 媒体保存", "媒体保存", 10)]
        end, block = _bounded_sections(rows, outline, ())[0]
        self.assertEqual(end, 4)
        self.assertEqual(block.rows, tuple(rows[:4]))
        other_printed_title = {**rows[2], "pages": [8], "line_end": 23}
        duplicate = [*rows[:2], other_printed_title, *rows[3:]]
        self.assertEqual(_bounded_sections(duplicate, outline, ()), {})

    def test_review_uses_a_distinct_printed_command_from_its_answers(self):
        review_chapter = "图像制作 / 复习题"
        quiz = source(1, "", "点击“保存为序列”。", 11, chapter=review_chapter)
        rule = source(2, "", "设置输出位置后，点击“保存为序列”。", 8, chapter="图像制作 / 导出步骤")
        other = source(3, "", "用“保存为序列”归档。", 18, chapter="文件归档 / 归档格式")
        duplicate = source(4, "", "单击“保存为序列”。", 12, chapter="图像制作 / 思考题")
        unquoted = source(5, "", "可以保存为序列文件。", 9, chapter="图像制作 / 文件类型")
        rows = [quiz, rule, other, duplicate, unquoted]
        index = ParentIndex(Catalog(rows, {}))
        index.load("guide")
        self.assertEqual([hit for _, hit in index.blocks([quiz])], [quiz])
        header = {"page": 11, "kind": "page_header", "text": "答案", "line_start": 1, "line_end": 1}
        index = ParentIndex(Catalog(rows, {}))
        index.load_rows("guide", rows, layout=[header])
        self.assertEqual([hit for _, hit in index.blocks([quiz])], [rule, quiz])
        self.assertEqual([hit for _, hit in index.blocks([other])], [other])
        shared = [source(n, "", "点击“保存为序列”。", n + 13, chapter=f"图像制作 / 第{n}节") for n in (6, 7)]
        index = ParentIndex(Catalog([*rows, *shared], {}))
        index.load_rows("guide", [*rows, *shared], layout=[header])
        self.assertEqual([hit for _, hit in index.blocks([quiz])], [quiz])

    def test_review_reread_can_offer_only_unconfirmed_originals(self):
        question = "怎么定输出位置？"
        header = {"page": 11, "kind": "page_header", "text": "答案", "line_start": 1, "line_end": 1}
        with TemporaryDirectory() as folder:
            path = Path(folder) / "guide.pdf"
            with pymupdf.open() as doc:
                for _ in range(18):
                    doc.new_page()
                doc.save(path)
            original = {"original_file": str(path)}
            quiz = source(1, "", "点击“保存为序列”。", 11, chapter="图像制作 / 复习题", **original)
            rule = source(2, "", "设置输出位置后，点击“保存为序列”。", 8, chapter="图像制作 / 导出步骤", **original)
            other = source(3, "", "用“保存为序列”归档。", 18, chapter="文件归档 / 归档格式", **original)
            for found in (False, True):
                with self.subTest(found=found):
                    catalog = Catalog([quiz, rule, other], {question: [quiz, other]}, layout=[header])

                    def reply(payload, call):
                        if call == 1:
                            self.assertEqual(len({p["section"] for p in payload["sources"]}), 3)
                            return decision("NO_SUPPORT", [])
                        self.assertEqual([p["section"] for p in payload["sources"]], [rule["chapter"]])
                        if not found:
                            return decision("NO_SUPPORT", [])
                        claim = {"answer": "设置输出位置", "proof": [proof(payload, "设置输出位置")]}
                        return decision("COMPLETE", [claim])

                    answer = ParentReader().ask(catalog, Client(reply), question)
                    self.assertEqual(answer["reader"]["model_calls"], 2)
                    self.assertFalse(answer["reader"]["independent_review"])
                    self.assertEqual(catalog.queries, [question])
                    if found:
                        group, = answer["groups"]
                        self.assertEqual(group["completeness"], "PARTIAL")
                        self.assertEqual(group["candidate_steps"][0]["text"], rule["text"])
                        verify_group_locations(group, catalog)
                    else:
                        self.assertEqual(answer["mode"], "no_support")
                        self.assertFalse(answer["groups"])

    def test_numbered_provision_can_be_bounded_by_its_printed_successor(self):
        with TemporaryDirectory() as folder:
            original = str(Path(folder) / "manual.pdf")
            with pymupdf.open() as pdf:
                for _ in range(4):
                    pdf.new_page()
                pdf.set_toc([[1, "6 工作准备.pdf", 1]])
                pdf.save(original)

            def row(n, label, text, page):
                return source(n, label, text, page, original_file=original)

            head = row(1, "", "6.2.1收件须按下列程序办理：", 2)
            item = row(2, "1", "1 按批准清单登记。", 2)
            note = row(3, "1", "条文说明：", 2)
            commentary = row(4, "1", "本规定用于说明登记的背景。", 2)
            next_clause = row(5, "6.2.2", "6.2.2 复核各值应见下表。", 3)
            table = row(6, "", "表6.2.2 核查数值", 3)
            successor = row(7, "6.2.3", "6.2.3 应及时归档。", 3)
            unrelated = row(8, "6.3.1", "6.3.1 核对交接回执。", 4)
            boundary = row(9, "6.3.2", "6.3.2 移交责任按协议确认。", 4)
            rows = [head, item, note, commentary, next_clause, table, successor, unrelated, boundary]
            index = ParentIndex(Catalog(rows, {}))
            index.load("guide")
            self.assertEqual(index.parents[item["article_id"]].rows, (head, item))
            self.assertEqual(index.parents[item["article_id"]].article_number, "6.2.1")
            self.assertTrue(index.parents[item["article_id"]].whole)
            self.assertFalse(index.parents[commentary["article_id"]].whole)
            self.assertFalse(index.parents[table["article_id"]].whole)
            self.assertTrue(index.parents[unrelated["article_id"]].whole)
            selected = [(r, index.parents[r["article_id"]]) for r in (item, unrelated)]
            self.assertFalse(index.connected(selected))

            duplicate = row(10, "", "6.2.1这个号码又出现了。", 4)
            index = ParentIndex(Catalog([*rows, duplicate], {}))
            index.load("guide")
            self.assertFalse(index.parents[item["article_id"]].whole)

    def test_final_clause_ends_at_next_subsection_and_keeps_its_printed_list_heading(self):
        question = "两种办理方式分别什么时候登记？"
        with TemporaryDirectory() as folder:
            original = str(Path(folder) / "manual.pdf")
            with pymupdf.open() as pdf:
                for _ in range(4):
                    pdf.new_page()
                pdf.set_toc([[1, "6 办理", 1]])
                pdf.save(original)

            def row(n, label, text, page, **extras):
                return source(n, label, text, page, original_file=original, **extras)

            previous = row(1, "6.2.1", "6.2.1 办理前应核对编号。", 2)
            opening = row(2, "6.2.2", "6.2.2 申请登记时间如下：", 2, pages=[2, 3])
            early = row(3, "（1）", "（1）现场申请在当日登记。", 3)
            later = row(4, "（2）", "（2）邮寄申请在签收日登记。", 3)
            next_section = row(5, "6.3", "6.3 通知申请人", 3, kind="heading")
            next_rule = row(6, "6.3.1", "6.3.1 每周集中发送通知。", 3)
            catalog = Catalog([previous, opening, early, later, next_section, next_rule], {question: [early]})
            index = ParentIndex(catalog)
            index.load("guide")
            self.assertEqual(index.parents[previous["article_id"]].rows, (previous,))
            self.assertTrue(index.parents[previous["article_id"]].whole)
            self.assertEqual(index.parents[early["article_id"]].rows, (opening, early, later))
            self.assertTrue(index.parents[early["article_id"]].whole)

            def reply(payload, call):
                if call == 1:
                    return decision("COMPLETE", [{"answer": "现场当日，邮寄在签收日登记。",
                                                 "proof": [proof(payload, "当日登记"), proof(payload, "签收日登记")]}])
                self.assertEqual(payload["draft"]["A1"]["proof"][0], proof(payload, "申请登记时间如下"))
                return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

            result = ParentReader().ask(catalog, Client(reply), question, "guide")
            group, = result["groups"]
            self.assertEqual(group["completeness"], "COMPLETE")
            self.assertEqual(group["items"][0]["full_text"], opening["text"])
            verify_group_locations(group, catalog)

    def test_missing_numbered_item_prevents_coverage_after_printed_boundary_recovery(self):
        question = "快递申请和现场申请分别什么时候登记？"
        with TemporaryDirectory() as folder:
            original = str(Path(folder) / "manual.pdf")
            with pymupdf.open() as pdf:
                for _ in range(4):
                    pdf.new_page()
                pdf.set_toc([[1, "6 办理", 1]])
                pdf.save(original)

            def row(n, label, text, **extras):
                return source(n, label, text, 2, original_file=original, **extras)

            opening = row(1, "6.2.2", "6.2.2 申请登记时间如下：")
            early = row(2, "（1）", "（1）现场申请在当日登记。")
            different = row(3, "（3）", "（3）邮件申请在签收日登记。")
            next_section = row(4, "6.3", "6.3 通知申请人", kind="heading")
            catalog = Catalog([opening, early, different, next_section], {question: [early]})

            def reply(payload, call):
                if call == 1:
                    return decision("COMPLETE", [{"answer": "现场当日，快递在签收日登记。",
                                                 "proof": [proof(payload, "当日登记"), proof(payload, "签收日登记")]}])
                return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

            result = ParentReader().ask(catalog, Client(reply), question, "guide")
            group, = result["groups"]
            self.assertEqual(group["completeness"], "PARTIAL")
            self.assertIn("清单缺第2项", result["notice"])
            verify_group_locations(group, catalog)

    def test_oversized_parent_keeps_adjacent_pages_containing_retrieved_passages(self):
        question = "怎么设置后执行？"
        lead = {4: "此处是最初设置。", 5: "此页保留不能遗漏的前提。", 6: "接下来可执行。",
                11: "此处是另一种运行方式。"}
        rows = [source(page, "第1条", lead.get(page, "其他说明。") + "附加文字。" * 45, page)
                for page in range(2, 14)]
        other = source(20, "第2条", "另外一条规定。", 20)
        hits = [rows[9], rows[2], rows[4], other]
        catalog = Catalog([*rows, other], {question: hits})
        index = ParentIndex(catalog)
        index.load("guide")

        def fits(_, payload):
            return len(json.dumps(payload, ensure_ascii=False)) < 6500

        packet, _ = _initial_packet(index, index.blocks(hits, question), question, hits, fits)
        self.assertEqual([[row["page"] for row in block.rows] for block in packet.blocks], [[4, 5, 6], [20]])
        self.assertFalse(packet.blocks[0].whole)
        self.assertTrue(packet.blocks[1].whole)

        hits = [*rows[2:5], other]
        packet, _ = _initial_packet(index, index.blocks(hits, question), question, hits, fits)
        self.assertEqual([[row["page"] for row in block.rows] for block in packet.blocks], [[4, 5, 6], [20]])
        self.assertFalse(packet.blocks[0].whole)

    def test_directory_keeps_late_roots_and_reference_sections(self):
        rows = [source(n, "", f"这是装配说明{n}。", n, chapter=f"第{n}章装配 / 零件") for n in range(1, 31)]
        root_definition = source(32, "", "规格类别是 X 类。", 32, chapter="通用 / 术语定义")
        tail_appendix = source(33, "", "参看标签。", 33, chapter="附录")
        index = ParentIndex(Catalog([*rows, root_definition, tail_appendix], {}))
        index.load("guide")
        sections = set(index.directory("装配步骤", rows).values())
        self.assertIn(("guide", "第30章装配"), sections)
        self.assertIn(("guide", "通用 / 术语定义"), sections)
        self.assertIn(("guide", "附录"), sections)
        self.assertTrue(all(("guide", f"第{n}章装配") in sections for n in range(1, 31)))
        self.assertEqual(index._section_hits("规格类别", ("guide", "通用")), [root_definition])

    def test_directory_preserves_definition_under_budget_and_searches_selected_branch(self):
        rows = [
            source(n, "第1条", f"本章专门处理第{n}类材料。", n,
                   chapter=f"第{n}章不同业务实施步骤及材料检查程序 / 表格")
            for n in range(1, 100)
        ]
        wanted = source(100, "第2条", "备用设备属于丙类。", 105, chapter="附录 / 术语定义")
        distractor = source(101, "第3条", "正式设备属于丁类。", 106, chapter="日常处理 / 设备")
        question = "只用备用的该选哪个类别？"
        catalog = Catalog([*rows, wanted, distractor], {question: rows[:1], "类别": [distractor]})

        def reply(payload, call):
            if call == 1:
                sections = payload["directory"][0]["sections"]
                self.assertLess(len(sections), len(rows))
                section_id = next(key for key, (path, _) in sections.items() if path == "附录 / 术语定义")
                return {**decision("SEARCH", [], missing="缺备用设备的分类。", lookup="类别"), "section": section_id}
            self.assertNotIn("正式设备", json.dumps(payload, ensure_ascii=False))
            return decision("COMPLETE", [{"answer": "丙类", "proof": [proof(payload, "属于丙类")]}])

        client = Client(reply)
        client.num_ctx = 4400
        answer = ParentReader().ask(catalog, client, question, "guide")
        group, = answer["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertEqual(group["items"][0]["pdf_page_start"], 105)
        self.assertEqual(catalog.queries, [question])
        self.assertEqual(answer["reader"]["model_calls"], 2)
        verify_group_locations(group, catalog)

    def test_printed_contents_supersede_caption_headings_and_keep_section_together(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "original.pdf"
            with pymupdf.open() as doc:
                toc = doc.new_page()
                toc.insert_text((72, 120), "Contents\nA Technical\nSetup.....2\nUse.....4\nDefinitions.....5")
                for number in range(1, 6):
                    page = doc.new_page()
                    page.insert_text((72, page.rect.height - 28), f"A-{number}")
                doc.save(path)
            extra = {"original_file": str(path)}
            rows = [
                source(1, "", "Setup", 3, chapter="1 插图", **extra),
                source(2, "", "安装后需要登记。请参见第A-5页。", 3, chapter="2 插图", **extra),
                source(3, "", "临时安装有例外。", 4, chapter="3 插图", **extra),
                source(4, "", "Use", 5, chapter="4 插图", **extra),
                source(5, "", "Definitions", 6, chapter="5 插图", **extra),
            ]
            index = ParentIndex(Catalog(rows, {}))
            index.load("guide")
            directory = list(index.directory("Setup", rows[:2]).values())
            self.assertIn(("guide", "A Technical / Setup"), directory)
            self.assertTrue(all("插图" not in path for _, path in directory))
            self.assertTrue(index.parents[rows[1]["article_id"]].whole)
            self.assertEqual(index.parents[rows[1]["article_id"]].rows, tuple(rows[:3]))
            self.assertEqual(index.directory_page(("guide", "A Technical / Setup")), 3)
            self.assertEqual([hit for _, hit in index.blocks([rows[1]])], [rows[1], rows[4]])
            self.assertTrue(index.connected([(row, index.parents[row["article_id"]]) for row in (rows[1], rows[4])]))
            self.assertEqual(list(index.cited_pages(rows[1], "另见第5页。")), [])
            index.page_offsets["guide"][""] = 1
            self.assertEqual(list(index.cited_pages(rows[1], "另见第5页。")), [("guide", 6)])

    def test_printed_contents_title_can_be_drawn_after_its_english_chapters(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "original.pdf"
            with pymupdf.open() as doc:
                toc = doc.new_page()
                toc.insert_text((60, 100), "\n".join(
                    ["Chapter 1", "Operation", "1", *(f"Operation {n}.....{n}" for n in range(1, 8)),
                     "Chapter 2", "Review", "8", *(f"Review {n}.....{n}" for n in range(8, 14))]))
                toc.insert_text((60, 66), "CONTENTS")
                for number in range(1, 14):
                    page = doc.new_page()
                    page.insert_text((60, page.rect.height - 25), str(number))
                doc.save(path)

            headings, offsets = pdf_navigation(str(path))
            self.assertEqual(offsets[""], 1)
            self.assertIn(("Chapter 1 Operation / Operation 7", "Operation 7", 8), headings)
            self.assertIn(("Chapter 2 Review / Review 8", "Review 8", 9), headings)

    def test_verified_printed_boundaries_reparent_incomplete_bookmarks(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "compiled.pdf"
            with pymupdf.open() as doc:
                contents = doc.new_page()
                contents.insert_text((64, 90), "Contents\nIntake.....1\nInspection.....4\nReporting.....6\nArchive.....8")
                for physical, body in enumerate(("Intake", "Receive forms", "Inspection", "Calibrate scales",
                                                 "Reporting", "Submit report", "Archive", "Store records"), 2):
                    page = doc.new_page()
                    page.insert_text((64, 90), body)
                    page.insert_text((64, page.rect.height - 28), str(physical - 1))
                doc.set_toc([[1, "Intake", 2], [2, "Receive forms", 3], [2, "Calibrate scales", 5],
                             [1, "Submit report", 7], [2, "Store records", 9]])
                doc.save(path)

            headings, _ = pdf_navigation(str(path))
            self.assertEqual(headings, (("Intake", "Intake", 2), ("Intake / Receive forms", "Receive forms", 3),
                                        ("Inspection", "Inspection", 4),
                                        ("Inspection / Calibrate scales", "Calibrate scales", 5),
                                        ("Reporting", "Reporting", 6),
                                        ("Reporting / Submit report", "Submit report", 7),
                                        ("Archive", "Archive", 8), ("Archive / Store records", "Store records", 9)))

            duplicate = Path(folder) / "ambiguous.pdf"
            with pymupdf.open(path) as doc:
                doc[4].insert_text((64, 117), "Inspection")
                doc.save(duplicate)
            fallback, _ = pdf_navigation(str(duplicate))
            self.assertIn(("Intake / Calibrate scales", "Calibrate scales", 5), fallback)

    def test_printed_section_can_end_before_a_joined_next_page_heading(self):
        rows = [
            source(1, "", "Setup", 2, line_start=4, line_end=4),
            source(2, "", "Follow the limits in this section.", 2, line_start=5, line_end=5),
            source(3, "", "Press the key\nTroubleshooting", 2, pages=[2, 3], line_start=6, line_end=1),
            source(4, "", "Check the status light.", 3, line_start=2, line_end=2),
        ]
        outline = (("Setup", "Setup", 2), ("Troubleshooting", "Troubleshooting", 3))
        end, block = _bounded_sections(rows, outline, (), openers={3: "Status light"})[0]
        self.assertEqual(end, 3)
        self.assertTrue(block.whole)
        self.assertEqual(block.rows, tuple(rows[:3]))

    def test_wrapped_decimal_ordinal_requires_both_parts_and_the_immediate_title(self):
        outline = (("4.2. Apply", "4.2. Apply", 4), ("4.3. Use", "4.3. Use", 4))
        rows = [source(i, "", text, 4, line_start=i, line_end=i) for i, text in
                enumerate(("4.2.", "Apply", "Keep this receipt.", "4.3.", "Use"), 1)]
        end, block = _bounded_sections(rows, outline, ())[0]
        self.assertEqual(end, 3)
        self.assertEqual(block.rows, tuple(rows[:3]))
        for other in ("4.20.", "4.1.", "4.2.3."):
            self.assertEqual(_bounded_sections([{**rows[0], "text": other}, *rows[1:]], outline, ()), {})
        self.assertEqual(_bounded_sections([rows[0], *rows[2:]], outline, ()), {})
        self.assertEqual(_bounded_sections([rows[0], {**rows[1], "text": "Apply now"}, *rows[2:]],
                                           outline, ()), {})

    def test_wrapped_contents_labels_require_the_printed_heading_on_the_destination(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "manual.pdf"
            with pymupdf.open() as doc:
                toc = "Contents\nStart .... 2\nSetting up the\nwork area .... 3\nUnrelated caption\n" \
                      "Storage .... 4\nRepeated caption\nLabels .... 5\nEnd .... 6"
                for n, body in enumerate((toc, "Start", "Setting up\nthe work area\nDo this first.",
                                          "Storage", "Repeated caption Labels\nRepeated caption Labels", "End"), 1):
                    page = doc.new_page()
                    page.insert_text((50, 120), body)
                    page.insert_text((50, 810), str(n))
                doc.save(path)
            outline, _ = pdf_navigation(str(path))
            self.assertEqual([title for _, title, _ in outline],
                             ["Start", "Setting up the work area", "Storage", "Labels", "End"])

    def test_bookmarks_align_split_titles_and_keep_body_on_its_own_side(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "original.pdf"
            outline = [[1, "1 Registration", 1], [1, "2 Operations", 2], [2, "2.1 Prepare", 2],
                       [2, "2.2 Run", 2], [2, "2.3 Inspect", 2]]
            with pymupdf.open() as doc:
                doc.new_page().insert_text((60, 100), "1 Registration\nRetain the original record.")
                doc.new_page().insert_text((60, 100), "2 Operations\n2.1\nPrepare\nRead the test limit.\n"
                                          "2.2\nRun\nUse the temporary tool.\n2.3 Inspect")
                doc.set_toc(outline)
                doc.save(path)
            pieces = [(1, 1, 1, "1 Registration"), (1, 2, 2, "Retain the original record."),
                      (2, 2, 2, "2.1"), (2, 4, 5, "Read the test limit.\n2.2"),
                      (2, 6, 7, "Run\nUse the temporary tool."), (2, 8, 8, "2.3 Inspect")]
            rows = [source(i, "", text, page, original_file=str(path), line_start=start, line_end=end)
                    for i, (page, start, end, text) in enumerate(pieces, 1)]
            layout = [{"page": 2, "line_start": n, "line_end": n, "text": text, "kind": "page_header"}
                      for n, text in [(1, "2 Operations"), (3, "Prepare")]]
            index = ParentIndex(Catalog(rows, {}, layout=layout))
            index.load("guide")
            registration, preparation, run = (index.parents[rows[i]["article_id"]] for i in (1, 3, 4))
            self.assertTrue(all(block.whole for block in (registration, preparation, run)))
            self.assertEqual(registration.rows, tuple(rows[:2]))
            self.assertEqual(preparation.rows, tuple(rows[2:4]))
            self.assertEqual(run.rows, (rows[4],))
            self.assertEqual(run.section, ("guide", "2 Operations / 2.2 Run"))

            ambiguous = [*rows, source(7, "", "2.1 Prepare", 2, original_file=str(path),
                                       line_start=9, line_end=9)]
            index = ParentIndex(Catalog(ambiguous, {}, layout=layout))
            index.load("guide")
            self.assertFalse(index.parents[rows[1]["article_id"]].whole)
            self.assertFalse(index.parents[rows[3]["article_id"]].whole)

    def test_unnumbered_bookmarks_keep_the_verified_full_printed_section(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "original.pdf"
            with pymupdf.open() as doc:
                doc.new_page().insert_text((60, 100), "1 Controls\nGeneral information.\n1.1 Recording\n"
                                          "Record at the selected rate.")
                doc.new_page().insert_text((60, 100), "If the storage is full, recording stops.\n"
                                          "1.2 Playback\nSelect a recording first.")
                doc.set_toc([[1, "1 Controls", 1], [2, "Recording", 1], [2, "Playback", 2]])
                doc.save(path)
            rows = [
                source(1, "", "1 Controls", 1, kind="heading"),
                source(2, "", "General information.", 1),
                source(3, "", "1.1 Recording", 1, kind="heading"),
                source(4, "", "Record at the selected rate.", 1),
                source(5, "", "If the storage is full, recording stops.", 2),
                source(6, "", "1.2 Playback", 2, kind="heading"),
                source(7, "", "Select a recording first.", 2),
            ]
            rows = [{**row, "original_file": str(path)} for row in rows]
            index = ParentIndex(Catalog(rows, {}))
            index.load("guide")
            block = index.parents[rows[3]["article_id"]]
            self.assertTrue(block.whole)
            self.assertEqual(block.section, ("guide", "1 Controls / Recording"))
            self.assertEqual(block.rows, tuple(rows[2:5]))

            ambiguous = source(8, "", "1.8 Playback", 2, kind="heading", original_file=str(path))
            index = ParentIndex(Catalog([*rows, ambiguous], {}))
            index.load("guide")
            self.assertFalse(index.parents[rows[3]["article_id"]].whole)

            numbered_outline = [
                ("1 Controls / Recording", "Recording", 1),
                ("1 Controls / 1.3 Playback", "1.3 Playback", 2),
            ]
            self.assertEqual(_bounded_sections(rows, numbered_outline, ()), {})

    def test_printed_appendix_keeps_its_indented_copy_of_a_chapter(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "original.pdf"
            with pymupdf.open() as doc:
                contents = doc.new_page()
                contents.insert_text((72, 100), "Contents")
                labels = [(72, "第一章 条款.....1"), (88, "复核.....2"),
                          (72, "附录 电子流程.....3"), (88, "第一章 条款.....3"),
                          (104, "复核.....4"), (104, "结果.....5")]
                for i, (left, title) in enumerate(labels, 1):
                    contents.insert_text((left, 100 + i * 20), title, fontname="china-s")
                for number in range(1, 6):
                    page = doc.new_page()
                    page.insert_text((72, page.rect.height - 28), str(number))
                doc.save(path)
            extra = {"original_file": str(path)}
            rows = [source(1, "", "第一章 条款", 2, **extra),
                    source(2, "", "复核", 3, **extra),
                    source(3, "", "复核纸质记录。", 3, **extra),
                    source(4, "", "第一章 条款", 4, **extra),
                    source(5, "", "复核", 5, **extra),
                    source(6, "", "复核上传记录。", 5, **extra),
                    source(7, "", "结果", 6, **extra)]
            index = ParentIndex(Catalog(rows, {}))
            index.load("guide")
            appendix = ("guide", "附录 电子流程")
            main = ("guide", "第一章 条款 / 复核")
            electronic = ("guide", "附录 电子流程 / 第一章 条款 / 复核")
            self.assertEqual(index.directory_page(main), 3)
            self.assertEqual(index.directory_page(electronic), 5)
            self.assertEqual(index.parents[rows[5]["article_id"]].section, electronic)
            self.assertIn(rows[5], index._section_hits("复核记录", appendix, limit=10))
            self.assertNotIn(rows[2], index._section_hits("复核记录", appendix, limit=10))

    def test_numbered_printed_contents_keep_subsections_under_chapter(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "original.pdf"
            with pymupdf.open() as doc:
                contents = doc.new_page()
                contents.insert_text((72, 100), "Contents\n1 Conditions.....1\n1.1 Timing.....2\n2 Results.....3\n3 Review.....4")
                for n in range(1, 5):
                    page = doc.new_page()
                    page.insert_text((72, page.rect.height - 28), str(n))
                doc.save(path)
            extra = {"original_file": str(path)}
            rows = [source(1, "", "1. Conditions", 2, **extra),
                    source(2, "", "1.1\x07Timing", 3, **extra),
                    source(3, "", "公开之后十日内确认。", 3, **extra),
                    source(4, "", "2 Results", 4, **extra),
                    source(5, "", "3 Review", 5, **extra)]
            index = ParentIndex(Catalog(rows, {}))
            index.load("guide")
            section = ("guide", "1 Conditions / 1.1 Timing")
            self.assertEqual(index.directory_page(section), 3)
            self.assertEqual(index.parents[rows[2]["article_id"]].section, section)
            self.assertTrue(index.parents[rows[2]["article_id"]].whole)
            self.assertIn(rows[2], index._section_hits("何时确认", ("guide", "1 Conditions")))

    def test_numbered_contents_align_with_unnumbered_original_headings(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "original.pdf"
            printed = ("Registration", "1.1 Prerequisites", "Delivery", "Inspection")
            with pymupdf.open() as doc:
                page = doc.new_page()
                page.insert_text((72, 100), "Contents\n1.Registration.....1\n1.1 Prerequisites.....2\n"
                                 "2. Delivery.....3\n3. Inspection.....4")
                for n, title in enumerate(printed, 1):
                    page = doc.new_page()
                    page.insert_text((72, 100), title)
                    if title == "Delivery":
                        page.insert_text((72, 125), "Retain the original receipt.")
                    page.insert_text((72, page.rect.height - 28), str(n))
                doc.save(path)
            extra = {"original_file": str(path)}
            head, receipt, tail = (
                source(3, "", "Delivery", 4, **extra),
                source(4, "", "Retain the original receipt.", 4, **extra),
                source(5, "", "Inspection", 5, **extra),
            )
            rows = [source(1, "", printed[0], 2, **extra), source(2, "", printed[1], 3, **extra),
                    head, receipt, tail]
            index = ParentIndex(Catalog(rows, {}))
            index.load("guide")
            self.assertEqual(index.directory_page(("guide", "1.Registration / 1.1 Prerequisites")), 3)
            found = index.parents[receipt["article_id"]]
            self.assertTrue(found.whole)
            self.assertEqual(found.rows, (head, receipt))

            # A title may be present on the printed page but omitted by the passage index.
            without_titles = ParentIndex(Catalog([*rows[:2], receipt, {**tail, "text": "Inspect the receipt."}], {}))
            without_titles.load("guide")
            self.assertTrue(without_titles.parents[receipt["article_id"]].whole)

            merged = source(6, "", "Prepare a label.\nDelivery", 3, pages=[3, 4], line_end=1, **extra)
            for line, expected in ((1, True), (2, False)):
                index = ParentIndex(Catalog([*rows[:2], {**merged, "line_end": line}, receipt, tail], {}))
                index.load("guide")
                self.assertEqual(index.parents[receipt["article_id"]].whole, expected)

            incomplete = ParentIndex(Catalog([*rows[:2], receipt], {}))
            incomplete.load("guide")
            self.assertFalse(incomplete.parents[receipt["article_id"]].whole)

    def test_contents_page_with_split_titles_leaders_and_folios_is_only_navigation(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "original.pdf"
            with pymupdf.open() as doc:
                for existing_body in (False, True):
                    page = doc.new_page()
                    page.insert_text((72, 100), "目次", fontname="china-s")
                    for i, heading in enumerate(("Conditions", "Timing", "Results"), 1):
                        y = 100 + i * 22
                        page.insert_text((72, y), heading)
                        page.insert_text((200, y), ".......")
                        page.insert_text((400, y), str(i + 2))
                    if existing_body:
                        page.insert_text((72, 220), "Keep original records for review.")
                doc.save(path)
            extra = {"original_file": str(path)}
            toc = source(1, "", "Timing", 1, chapter="Timing", **extra)
            main = source(2, "", "Keep original records for review.", 2, **extra)
            index = ParentIndex(Catalog([toc, main], {"records": [toc, main]}))
            self.assertEqual(index.retrieve("records", "guide"), [main])
            self.assertNotIn(toc["article_id"], index.parents)

    def test_reviewer_can_keep_only_the_answered_part(self):
        row = source(1, "第1条", "收件时交回存根。", 2)
        catalog = Catalog([row], {"谁归档，带哪张单": [row]})
        def reply(payload, call):
            if call == 1:
                key = proof(payload, "交回存根")
                return decision("COMPLETE", [{"answer": "交存根。", "proof": [key]},
                                              {"answer": "甲岗归档。", "proof": [key]}])
            return {"status": "PARTIAL", "supported": ["A1"], "missing": "谁归档"}
        answer = ParentReader().ask(catalog, Client(reply), "谁归档，带哪张单", "guide")
        group, = answer["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertEqual(group["missing_note"], "尚缺“谁归档”的直接原文依据。")
        self.assertEqual([s["text"] for s in group["candidate_steps"]], ["收件时交回存根。"])

    def test_conditional_review_requires_a_question_witness_and_keeps_the_printed_scope(self):
        scope, instruction = "计量检定已经过期的仪器应停止使用。", "停用记录由设备管理员保存。"
        row = source(1, "第1条", scope + instruction, 2)
        for known in (True, False):
            with self.subTest(known=known):
                statement = "这台仪器的计量检定已经过期。" if known else "没核实这台仪器的计量检定是否过期。"
                question = statement + "仅依据该规范，请确认是否应停用及谁保存记录。"
                catalog = Catalog([row], {question: [row]})

                def reply(payload, call):
                    scope_key = proof(payload, scope)
                    action_key = proof(payload, instruction)
                    if call == 1:
                        return decision("COMPLETE", [{"answer": "停用并由管理员保存记录。", "proof": [action_key]}])
                    self.assertNotIn("draft", payload)
                    self.assertEqual(payload["candidate_proofs"]["A1"], [scope_key, action_key])
                    facts = payload["stated_facts"]
                    self.assertNotIn("仅依据该规范", facts.values())
                    if known:
                        self.assertIn(statement.rstrip("。"), facts.values())
                    else:
                        self.assertTrue(payload["unchecked"])
                        self.assertFalse(facts)
                    return {"supported": ["A1"], "status": "COMPLETE", "missing": "",
                            "bindings": {"A1": {"kind": "CASE", "facts": list(facts),
                                                "proof": [scope_key, action_key]}}}

                result = ParentReader(condition_witnesses=True).ask(catalog, Client(reply), question, "guide")
                group, = result["groups"]
                self.assertEqual(group["completeness"], "COMPLETE" if known else "PARTIAL")
                self.assertEqual([s["quote"] for s in group["items"][0]["segments"]], [scope, instruction])
                self.assertEqual(result["reader"]["model_calls"], 2)

    def test_review_with_no_missing_fact_binding_does_not_ask_for_stated_fact(self):
        row = source(1, "", "封口干燥时移入西格。", 2)
        cases = (("封口已经干燥，移到哪里？", "RULE", "封口已经干燥"),
                 ("还没核实封口是否干燥，移到哪里？", "NEED_FACT", "移到哪里"))
        for question, kind, missing in cases:
            with self.subTest(kind=kind):
                catalog = Catalog([row], {question: [row]})

                def reply(payload, call):
                    key = proof(payload, "移入西格")
                    if call == 1:
                        return decision("COMPLETE", [{"answer": "移入西格。", "proof": [key]}])
                    return {"status": "NEED_CLARIFY", "missing": missing, "supported": ["A1"],
                            "bindings": {"A1": {"kind": kind, "facts": [], "proof": [key]}}}

                result = ParentReader(condition_witnesses=True).ask(catalog, Client(reply), question)
                self.assertEqual(result["groups"][0]["completeness"], "PARTIAL")
                if kind == "RULE":
                    self.assertNotIn("需核实", result["notice"])
                else:
                    self.assertIn("还没核实封口是否干燥", result["notice"])

    def test_case_witness_requires_an_available_stated_fact(self):
        row = source(1, "", "档案号用于标识已登记的档案。", 2)
        packet = Packet.build([ParentBlock((row,))])
        claims = {"A1": {"proof": ["P1.1"]}}
        candidates = (("档案号用来做什么？", False),
                      ("还没核实这份档案是否登记，档案号能用于它吗？", False),
                      ("这份档案已登记。档案号能用于它吗？", True))
        for question, satisfied in candidates:
            with self.subTest(question=question):
                payload, schema = prepare(packet, claims, question, {})
                kinds = schema["properties"]["A1"]["properties"]["kind"]["enum"]
                self.assertEqual(bool(payload["stated_facts"]), satisfied)
                self.assertEqual("CASE" in kinds, satisfied)
                self.assertIn("NEED_FACT", kinds)

    def test_unchecked_statement_binds_neither_model_name_nor_filesystem_as_fact(self):
        from v2_pipeline.manual_library.condition_review import _question_facts

        for unknown in ("我还没有查清设备型号", "还没看当前存储空间是什么文件系统", "没查过仪器到底何时校准的"):
            with self.subTest(unknown=unknown):
                question = f"备件已经取回，{unknown}。能确定现在适用吗？"
                facts, unchecked = _question_facts(question)
                self.assertIn("备件已经取回", facts.values())
                self.assertNotIn(unknown, facts.values())
                self.assertIn(unknown, unchecked)

    def test_partial_review_cannot_show_a_note_saying_everything_is_covered(self):
        row = source(1, "第1条", "收件时交回存根。", 2)
        catalog = Catalog([row], {"谁归档，带哪张单": [row]})

        def reply(payload, call):
            if call == 1:
                key = proof(payload, "交回存根")
                return decision("COMPLETE", [{"answer": "交存根。", "proof": [key]},
                                              {"answer": "甲岗归档。", "proof": [key]}], missing="无缺项")
            return {"status": "COMPLETE", "supported": ["A1"], "missing": "无缺项"}

        result = ParentReader().ask(catalog, Client(reply), "谁归档，带哪张单", "guide")
        group, = result["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertIn("缺少经复核的引文", group["missing_note"])
        self.assertNotIn("无缺项", result["notice"])

    def test_review_accepts_only_explicit_no_gap_labels(self):
        question = "收件时交回什么？"
        row = source(1, "第1条", "收件时交回存根。", 2)
        catalog = Catalog([row], {question: [row]})
        cases = (
            ("", " None。 ", "COMPLETE"),
            ("无缺项", "无缺项。", "COMPLETE"),
            ("", "None of the exceptions is provided.", "PARTIAL"),
            ("没有找到交回条件。", "none", "PARTIAL"),
        )
        for draft_note, review_note, expected in cases:
            with self.subTest(draft=draft_note, review=review_note):
                def reply(payload, call):
                    if call == 1:
                        key = proof(payload, "交回存根")
                        return decision("COMPLETE", [{"answer": "交回存根。", "proof": [key]}], missing=draft_note)
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": review_note}

                result = ParentReader().ask(catalog, Client(reply), question, "guide")
                self.assertEqual(result["groups"][0]["completeness"], expected)
                if draft_note == "没有找到交回条件。":
                    self.assertEqual(result["notice"], "仍有事项缺少可核对的原文。")

    def test_refusal_with_valid_citations_can_keep_a_verified_precondition(self):
        question = "今天允许启用这个装置吗？我没有本次校验的结论。"
        row = source(1, "第1条", "装置校验合格后方可启用。", 2)
        catalog = Catalog([row], {question: [row]})

        for verdict in ("NEED_CLARIFY", "COMPLETE", "NO_SUPPORT"):
            with self.subTest(verdict=verdict):
                def reply(payload, call):
                    if call == 1:
                        key = proof(payload, row["text"])
                        return decision("NO_SUPPORT", [{"answer": "需确认校验结论。", "proof": [key]}],
                                        missing="本次校验的结论")
                    self.assertEqual(list(payload["draft"]), ["A1"])
                    return {"status": verdict, "supported": ["A1"] if verdict != "NO_SUPPORT" else [],
                            "missing": ""}

                answer = ParentReader().ask(catalog, Client(reply), question, "guide")
                self.assertEqual(answer["reader"]["model_calls"], 2)
                self.assertTrue(answer["reader"]["independent_review"])
                if verdict == "NO_SUPPORT":
                    self.assertEqual(answer["mode"], "no_support")
                    self.assertEqual(answer["groups"], [])
                else:
                    group, = answer["groups"]
                    self.assertEqual(group["completeness"], "PARTIAL")
                    self.assertIn("本次校验的结论", group["missing_note"])
                    self.assertNotIn("P1.1", group["missing_note"])
                    self.assertEqual(group["items"][0]["snippet"], row["text"])
                    verify_group_locations(group, catalog)

    def test_unbacked_policy_is_not_published_as_clarification(self):
        question = "这台设备允许重置吗？"
        row = source(1, "第1条", "设备只有在完成校验后方可重置。", 2)
        catalog = Catalog([row], {question: [row]})

        for status in ("NEED_CLARIFY", "NO_SUPPORT"):
            with self.subTest(status=status):
                def reply(payload, call):
                    return decision(status, [], missing="P1.1 要求等待 30 分钟才允许重置。")

                result = ParentReader().ask(catalog, Client(reply), question, "guide")
                self.assertEqual(result["groups"], [])
                self.assertEqual(result["notice"],
                                 "还需核实现场条件后再判断。" if status == "NEED_CLARIFY"
                                 else "尚未找到能回答该问题的原文。")
                self.assertTrue(result["review_passages"])

    def test_clarification_can_quote_a_condition_from_approved_original(self):
        question = "这台设备允许重置吗？"
        row = source(1, "第1条", "设备只有在完成校验后方可重置。", 2)
        catalog = Catalog([row], {question: [row]})

        def reply(payload, call):
            if call == 1:
                return decision("NEED_CLARIFY", [{"answer": "先核对现场条件。", "proof": [proof(payload, row["text"])]}])
            return {"status": "NEED_CLARIFY", "supported": ["A1"], "missing": "完成校验"}

        result = ParentReader().ask(catalog, Client(reply), question, "guide")
        self.assertEqual(result["notice"], "还需核对引文中的条件“完成校验”。")
        self.assertEqual(result["groups"][0]["items"][0]["snippet"], row["text"])

    def test_explicit_directory_followup_reads_the_unseen_part_of_a_cited_section(self):
        question = "怎样开始并查看工作位置？"
        section = "设备操作 / 工作位置"
        lead = source(1, "第1条", "先将定位销移至工作位。", 12, chapter=section)
        tail = source(2, "第1条", "随后查看定位销的标记。", 13, chapter=section)
        other = source(3, "第2条", "拆卸前确认其他机具已经停止。", 4, chapter="设备维护")
        for outcome in ("new_proof", "unhelpful", "wrong_section", "no_support"):
            with self.subTest(outcome=outcome):
                catalog = Catalog([lead, tail, other], {question: [other, tail]})
                reader = ParentReader()

                def count(text):
                    if lead["text"] in text and other["text"] in text:
                        return 8192
                    return len(text)

                reader.count = count

                def reply(payload, call):
                    if call == 1:
                        self.assertNotIn(lead["text"], json.dumps(payload, ensure_ascii=False))
                        key = next(key for doc in payload["directory"] for key, heading in doc["sections"].items()
                                   if heading[0] == section)
                        anchor = other["text"] if outcome == "wrong_section" else tail["text"]
                        if outcome == "no_support":
                            first = decision("NO_SUPPORT", [], missing="开始动作缺少依据。", lookup="怎样开始")
                        else:
                            first = decision("PARTIAL", [{"answer": anchor, "proof": [proof(payload, anchor)]}],
                                             missing="开始动作缺少依据。", lookup="怎样开始")
                        return {**first, "section": key}
                    if outcome == "wrong_section":
                        self.assertIn("draft", payload)
                        return {"status": "PARTIAL", "supported": ["A1"], "missing": "需要工作位置的正文。"}
                    self.assertEqual([b["section"] for b in payload["sources"]], [section])
                    if outcome == "unhelpful":
                        return decision("NO_SUPPORT", [])
                    return decision("COMPLETE", [
                        {"answer": "移动定位销。", "proof": [proof(payload, lead["text"])]},
                        {"answer": "检查标记。", "proof": [proof(payload, tail["text"])]},
                    ])

                answer = reader.ask(catalog, Client(reply), question, "guide")
                self.assertEqual(answer["reader"]["model_calls"], 2)
                group, = answer["groups"]
                self.assertEqual(group["completeness"], "PARTIAL")
                expected = {"new_proof": [12, 13], "unhelpful": [13], "wrong_section": [4], "no_support": [12, 13]}
                self.assertEqual([i["pdf_page_start"] for i in group["items"]], expected[outcome])
                verify_group_locations(group, catalog)

    def test_complete_quote_keeps_the_list_that_defines_its_applicability(self):
        head = source(1, "第1条", "遇到以下情况暂缓办理：", 4)
        one = source(2, "第1条", "（一）登记系统停止服务；", 4)
        two = source(3, "第1条", "（二）记录缺少签字。", 5)
        footer = source(4, "第1条", "遇到问题可查询进度。", 5)
        catalog = Catalog([head, one, two, footer], {"没签字还能办吗": [head]})

        def reply(payload, call):
            if call == 1:
                return decision("COMPLETE", [{"answer": "暂缓办理。", "proof": [proof(payload, "暂缓办理")]}])
            return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

        result = ParentReader().ask(catalog, Client(reply), "没签字还能办吗", "guide")
        group, = result["groups"]
        self.assertEqual(group["completeness"], "COMPLETE")
        self.assertEqual([i["article_id"] for i in group["items"]],
                         [r["article_id"] for r in (head, one, two)])
        self.assertEqual(group["steps"][0]["text"], "\n".join(r["text"] for r in (head, one, two)))
        verify_group_locations(group, catalog)

    def test_model_agreement_cannot_join_unrelated_sections_as_complete(self):
        row = source(1, "第1条", "出现该提示时设备可能出现故障。", 2, chapter="提示")
        general = source(2, "第2条", "无法自行排除故障时请联系技术人员。", 7, chapter="一般维修")
        catalog = Catalog([row, general], {"看到这个提示找谁": [row, general]})
        def reply(payload, call):
            if call == 1:
                return decision("COMPLETE", [{"answer": "出现该提示务必联系技术人员。",
                                              "proof": [proof(payload, "出现该提示"), proof(payload, "自行排除")]}])
            return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}
        answer = ParentReader().ask(catalog, Client(reply), "看到这个提示找谁", "guide")
        group, = answer["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertIn("同一情形", group["missing_note"])
        self.assertNotIn("verified_steps", group)
        self.assertNotIn("务必", group["candidate_steps"][0]["text"])
        verify_group_locations(group, catalog)

    def test_table_claim_keeps_its_caption_and_note_and_cannot_borrow_another_table(self):
        def shape(key):
            return {"id": key, "caption": key}

        header = source(1, "", "表4.1 装置甲\n| 适用类别 | 规格 |", 2, kind="table_header", table=shape("装置甲"))
        row = source(2, "", "| 二级 | 七天 |", 2, kind="table_row", table=shape("装置甲"))
        note = source(3, "", "注：室外作业另行核验。", 2, kind="table_note", table=shape("装置甲"))
        other_header = source(4, "", "表4.2 装置乙\n| 适用类别 | 规格 |", 2, kind="table_header", table=shape("装置乙"))
        other = source(5, "", "| 二级 | 五天 |", 2, kind="table_row", table=shape("装置乙"))
        question = "装置甲的二级规格是多少？"
        catalog = Catalog([header, row, note, other_header, other], {question: [row, other]})
        for crossed in (False, True):
            with self.subTest(crossed=crossed):
                def reply(payload, call):
                    if call == 1:
                        keys = [proof(payload, "七天")]
                        if crossed:
                            keys.append(proof(payload, "五天"))
                        return decision("COMPLETE", [{"answer": "七天。", "proof": keys}])
                    attached = payload["draft"]["A1"]["proof"]
                    for text in ("表4.1 装置甲", "室外作业"):
                        self.assertIn(proof(payload, text), attached)
                    self.assertEqual(proof(payload, "表4.2 装置乙") in attached, crossed)
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": ""}

                result = ParentReader().ask(catalog, Client(reply), question, "guide")
                group, = result["groups"]
                self.assertEqual(group["completeness"], "PARTIAL" if crossed else "COMPLETE")
                verify_group_locations(group, catalog)

    def test_table_review_keeps_only_the_selected_condition_for_each_result(self):
        columns = ["机型", "限制值"]
        table = {"id": "limits", "caption": "表1.1 限制值", "columns": columns}
        header = source(1, "", "表1.1 限制值\n| 机型 | 限制值 |", 3, kind="table_header", table=table)
        rows = [source(i, "", f"| {model} | 7 |", 3, kind="table_row", table={**table, "cells": [model, "7"]})
                for i, model in enumerate(("甲型", "乙型"), 2)]
        note = source(4, "", "注：只能在校验合格后启用。", 3, kind="table_note", table=table)
        unrelated = source(5, "第2条", "一般维修记录应归档。", 9, chapter="保养")
        question = "乙型校验合格后，使用的限制值是哪一行？"
        catalog = Catalog([header, *rows, note, unrelated], {question: [*rows, unrelated]})

        for choices in ("applicable", "both", "unread"):
            with self.subTest(choices=choices):
                def reply(payload, call):
                    alpha, beta = (proof(payload, f"| {model} | 7 |") for model in ("甲型", "乙型"))
                    if call == 1:
                        return decision("COMPLETE", [{"answer": "7。", "proof": [alpha, beta]}])
                    self.assertEqual(payload["table_rows"][beta]["cells"], {"机型": "乙型", "限制值": "7"})
                    self.assertNotIn("保养", [block["section"] for block in payload["sources"]])
                    used = {"applicable": [beta], "both": [alpha, beta], "unread": ["P99.1"]}[choices]
                    return {"status": "COMPLETE", "supported": ["A1"], "missing": "", "used_proofs": {"A1": used}}

                result = ParentReader().ask(catalog, Client(reply), question, "guide")
                self.assertEqual(result["reader"]["model_calls"], 2)
                if choices == "applicable":
                    group, = result["groups"]
                    self.assertEqual(group["completeness"], "COMPLETE")
                    self.assertEqual({item["article_id"] for item in group["items"]},
                                     {item["article_id"] for item in (rows[1], header, note)})
                    verify_group_locations(group, catalog)
                else:
                    self.assertFalse(any(group["completeness"] == "COMPLETE" for group in result["groups"]))

    def test_table_review_does_not_certify_a_contradicted_numeric_condition(self):
        question = "采样点离底部不超过三米。需要用哪个编号？"
        table = {"id": "limits", "caption": "表1.1 采样编号", "columns": ["采样点距底部距离(m)", "编号"]}
        header = source(1, "", "表1.1 采样编号\n| 采样点距底部距离(m) | 编号 |", 3,
                        kind="table_header", table=table)
        row = source(2, "", "| h>3 | 甲 |", 3, kind="table_row", table={**table, "cells": ["h>3", "甲"]})
        catalog = Catalog([header, row], {question: [row]})

        def reply(payload, call):
            key = proof(payload, "h>3")
            if call == 1:
                return decision("COMPLETE", [{"answer": "选甲。", "proof": [key]}])
            return {"status": "COMPLETE", "supported": ["A1"], "used_proofs": {"A1": [key]}, "missing": ""}

        result = ParentReader().ask(catalog, Client(reply), question, "guide")
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["notice"], "所引表格行的数量条件与题面不符。")
        self.assertFalse(table_bound_conflicts(question, table["columns"][0], "h≤300cm"))
        self.assertFalse(table_bound_conflicts(question, "采样点距底部距离(m)", "h≥3"))
        self.assertFalse(table_bound_conflicts(question, "升降台离起点高度(m)", "h>3"))

    def test_table_note_redirect_rejects_another_columns_printed_limit(self):
        columns = ["等级", "公差(%) / 甲类", "公差(%) / 乙类"]
        values = ["精装", "≥8", "≥6"]
        notes = ["另一工况应采用甲类的规定值。"]
        self.assertTrue(table_redirect_conflicts("公差为≥6%。", columns, values, notes))
        self.assertFalse(table_redirect_conflicts("公差为≥8%。", columns, values, notes))
        self.assertFalse(table_redirect_conflicts("公差为≥6%。", columns, values, []))

        table = {"id": "limits", "caption": "表1.1 公差", "columns": columns}
        header = source(1, "", "表1.1 公差\n| 等级 | 公差(%) / 甲类 | 公差(%) / 乙类 |", 3,
                        kind="table_header", table=table)
        row = source(2, "", "| 精装 | ≥8 | ≥6 |", 3, kind="table_row", table={**table, "cells": values})
        note = source(3, "", "注：另一工况应采用甲类的规定值。", 3, kind="table_note", table=table)
        question = "另一工况的精装等级公差如何查？"
        catalog = Catalog([header, row, note], {question: [row]})

        def reply(payload, call):
            keys = [proof(payload, "≥8 | ≥6"), proof(payload, "采用甲类")]
            if call == 1:
                return decision("COMPLETE", [{"answer": "公差为≥6%。", "proof": keys}])
            return {"status": "COMPLETE", "supported": ["A1"], "used_proofs": {"A1": keys}, "missing": ""}

        result = ParentReader().ask(catalog, Client(reply), question, "guide")
        group, = result["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertIn("表注要求改用另一列", group["missing_note"])
        self.assertNotIn("公差为≥6%", str(group["candidate_steps"]))
        self.assertEqual({item["article_id"] for item in group["items"]},
                         {header["article_id"], row["article_id"], note["article_id"]})
        verify_group_locations(group, catalog)

    def test_a_blank_requested_cell_is_not_a_complete_answer(self):
        columns = ["项目", "限制 / ≥A30", "限制 / A10"]
        cells = ["上限", "", "3"]
        self.assertTrue(requested_table_value_is_blank("A30 上限是多少？", "上限为3。", columns, cells))
        self.assertFalse(requested_table_value_is_blank("A10 上限是多少？", "上限为3。", columns, cells))
        self.assertFalse(requested_table_value_is_blank("A300 这一栏是多少？", "上限为3。", columns, cells))
        self.assertTrue(requested_table_value_is_blank("这个规格是多少？", "单元格为空白。", columns, cells))

    def test_invalid_source_id_never_publishes_model_statement(self):
        row = source(1, "第1条", "出入口宽度", 2)
        catalog = Catalog([row], {"什么宽度": [row]})
        client = Client(lambda p, n: decision("COMPLETE", [{"answer": "十米。", "proof": ["P999.1"]}]))
        answer = ParentReader().ask(catalog, client, "什么宽度", "guide")
        self.assertEqual(answer["groups"], [])
        self.assertEqual(answer["mode"], "no_support")
        self.assertEqual(answer["review_passages"][0]["article_id"], row["article_id"])
        self.assertEqual(len(client.calls), 1)

    def test_keeps_parent_context_available_without_a_model(self):
        lead = source(1, "第1条", "按清单办理。", 2)
        tail = source(2, "第1条", "特殊情形按附表处理。", 3)
        catalog = Catalog([lead, tail], {"查办理": [lead]})
        answer = ParentReader().ask(catalog, None, "查办理", "guide")
        self.assertEqual(answer["reader"]["model_calls"], 0)
        blocks = answer["evidence_blocks"][lead["article_id"]]["rows"]
        self.assertEqual([r["article_id"] for r in blocks], [lead["article_id"], tail["article_id"]])

    def test_long_section_cannot_use_the_budget_for_all_other_candidate_rules(self):
        lead = source(1, "第1条", "登记后交回存根。", 2)
        annex = source(2, "第1条", "核对位置。" * 45, 3)
        exception = source(3, "第2条", "跨区移交必须取得双方确认。" * 4, 8)
        catalog = Catalog([lead, annex, exception], {})
        index = ParentIndex(catalog)
        index.load("guide")
        hits = [lead, exception]

        def fits(_instruction, content):
            originals = (text for block in content["sources"] for row in block["original"] for text in row.values())
            return sum(len(text) for text in originals) <= len(lead["text"]) + len(annex["text"])

        packet, _ = _initial_packet(index, index.blocks(hits), "跨区移交", hits, fits)
        self.assertEqual([row["article_id"] for row, _ in packet.aliases.values()],
                         [lead["article_id"], exception["article_id"]])
        self.assertFalse(packet.blocks[0].whole)
        self.assertTrue(packet.blocks[1].whole)

    def test_oversized_table_support_keeps_the_actual_header(self):
        header = source(1, "", "设备｜螺钉长度", 2, kind="table_header", table={"id": "t1"})
        row = source(2, "", "三号｜15mm", 3, kind="table_row", table={"id": "t1"})
        index = ParentIndex(Catalog([header, row], {}))
        index.load("guide")
        fallback = index.excerpt(index.parents[row["article_id"]], row)
        self.assertEqual(fallback.rows, (header, row))
        self.assertFalse(fallback.whole)

    def test_intent_is_read_before_any_similar_procedure_and_expands_correct_branch(self):
        wrong = source(1, "", "两份记录合并到同一档案。", 10, chapter="档案 / 合并登记")
        right = source(2, "", "两份记录分别送往各自的档案柜。", 22, chapter="档案 / 分别登记")
        question = "我得把两份记录各自归档，该怎么办？"
        catalog = Catalog([wrong, right], {question: [wrong], "分别登记": [right]})
        def reply(payload, call):
            if call == 1:
                self.assertEqual(payload, {"question": question})
                return {"goal": "查分别登记的规定", "operation": "分别登记", "queries": []}
            self.assertNotIn("合并到同一档案", json.dumps(payload, ensure_ascii=False))
            return decision("COMPLETE", [{"answer": "分别送往各自的档案柜。",
                                          "proof": [proof(payload, "各自的档案柜")]}])
        answer = IntentReader().ask(catalog, Client(reply), question, "guide")
        group, = answer["groups"]
        self.assertEqual(group["completeness"], "COMPLETE")
        self.assertEqual(group["items"][0]["pdf_page_start"], 22)
        self.assertEqual(answer["reader"]["model_calls"], 2)
        self.assertFalse(answer["reader"]["independent_review"])
        self.assertFalse(validate_answer_group(answer, set(catalog.rows)))
        verify_group_locations(group, catalog)
