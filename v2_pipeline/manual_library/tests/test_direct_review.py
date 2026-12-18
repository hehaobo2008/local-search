"""Coverage checks for mixed packets using the real two-round reader."""
import unittest
from unittest.mock import patch

from v2_pipeline.manual_library import condition_review, direct_review
from v2_pipeline.manual_library.parent_blocks import ParentBlock
from v2_pipeline.manual_library.parent_reader import Packet, ParentReader
from v2_pipeline.manual_library.tests.test_parent_reader import Catalog, Client, decision, proof, source
from v2_pipeline.manual_library.verification.run_questions import verify_group_locations


class MixedPacketTests(unittest.TestCase):
    def setUp(self):
        table = {"id": "desk", "caption": "表1.1 窗口安排", "columns": ["事项", "窗口"]}
        self.header = source(2, "", "表1.1 窗口安排\n| 事项 | 窗口 |", 3, chapter="窗口安排",
                             kind="table_header", table=table)
        self.rows = [source(i, "", f"| {task} | {place} |", 3, chapter="窗口安排", kind="table_row",
                            table={**table, "cells": [task, place]})
                     for i, (task, place) in enumerate((("申领", "甲"), ("退换", "乙")), 3)]
        self.body = source(1, "第1条", "登记后交到前台。原件交给档案室。", 1, chapter="资料移交")

    def test_read_order_keeps_retrieval_ids_and_all_fragments(self):
        head = source(1, "", "未获批准不能登记。", 1)
        body = source(2, "", "经核实后登记。", 2)
        other = source(3, "", "登记后可以申请变更。", 3)
        packet = Packet.build([ParentBlock((head,), whole=False), ParentBlock((body,)), ParentBlock((other,))])
        original = list(packet.original)
        request = packet.payload("如何登记？", {}, None)
        self.assertEqual(request["sources"], [original[1], original[0], original[2]])
        self.assertEqual(proof(request, "未获批准"), "P1.1")
        self.assertEqual(proof(request, "经核实"), "P2.1")
        self.assertEqual(list(packet.original), original)
        packet = Packet.build([ParentBlock((head,), whole=False), ParentBlock((body,), whole=False)])
        self.assertEqual(packet.payload("登记", {}, None)["sources"], packet.original)

    def test_uncited_table_cannot_disable_question_review(self):
        question = "资料移交时会交到哪儿？原件交给谁？"
        catalog = Catalog([self.body, self.header, *self.rows], {question: [self.body, *self.rows]})

        def reply(payload, call):
            one, two = proof(payload, "交到前台"), proof(payload, "交给档案室")
            if call == 1:
                self.assertTrue(proof(payload, "| 申领 |"))
                self.assertEqual(list(payload["targets"]), ["T1", "T2"])
                return decision("COMPLETE", [{"target": "T1", "answer": "前台", "proof": [one]},
                                             {"target": "T2", "answer": "档案室", "proof": [two]}])
            self.assertNotIn("table_rows", payload)
            return {"status": "COMPLETE", "missing": "", "supported": ["A1", "A2"], "separate": False,
                    "bindings": {f"A{i}": {"target": f"T{i}", "kind": "RULE", "facts": [], "proof": [key]}
                                 for i, key in enumerate((one, two), 1)}}

        result = ParentReader(condition_witnesses=True).ask(catalog, Client(reply), question)
        self.assertEqual(result["groups"][0]["completeness"], "COMPLETE")
        verify_group_locations(result["groups"][0], catalog)

    def test_tighter_budget_keeps_the_evidence_and_authored_links_before_navigation(self):
        question = "资料移交时会交到哪儿？原件交给谁？"
        lead = source(1, "6.2.5", "6.2.5 登记后交到前台。原件按本规则第 二 章２．１．３ 移交。", 1, chapter="资料移交")
        rule = source(2, "2.1.3", "2.1.3 原件交给档案室。", 2, chapter="第2章范围")
        extra = [source(i, "", f"请参考第{i}号。", i, chapter=f"第{i}章管理部门{str(i)*5} / 清单")
                 for i in range(3, 44)]
        prompts = []
        for budget in (16000, 5000):
            client = Client(lambda payload, call: decision("NO_SUPPORT", []))
            client.num_ctx = budget
            catalog = Catalog([lead, rule, *extra], {question: [lead, rule]})
            ParentReader(condition_witnesses=True).ask(catalog, client, question)
            prompts.append(client.calls[0])
        full, short = prompts
        for key in ("targets", "sources", "references"):
            self.assertTrue(full[key])
            self.assertEqual(full[key], short[key])
        self.assertLess(len(short["directory"][0]["sections"]), len(full["directory"][0]["sections"]))

    def test_compact_review_does_not_hide_uncited_exceptions_or_reassign_source_ids(self):
        sources = [{"section": "甲", "original": [{"P1.1": "适用条件"}, {"P2.1": "材料要求"}]},
                   {"section": "乙", "original": [{"P3.1": "例外"}, {"P4.1": "此情形不适用"}]}]
        request = {"sources": sources, "candidate_proofs": {"A1": ["P2.1"]}}
        compact = condition_review.compact_context(request)
        self.assertEqual(compact["sources"][0], sources[0])
        self.assertEqual(compact["sources"][1], {"section": "乙", "original": [{"context": "例外\n此情形不适用"}]})
        self.assertEqual(compact["candidate_proofs"], request["candidate_proofs"])
        self.assertIn("P3.1", request["sources"][1]["original"][0])

    def test_failed_review_preserves_first_pass_evidence_without_certifying_it(self):
        question = "原件交给谁？"
        catalog = Catalog([self.body], {question: [self.body]})
        def respond(payload, call):
            if call == 1:
                return decision("COMPLETE", [{"answer": "档案室", "proof": [proof(payload, "交给档案室")]}])
            return {}
        result = ParentReader(condition_witnesses=True).ask(catalog, Client(respond), question)
        self.assertEqual(result["reader"]["model_calls"], 2)
        self.assertFalse(result["reader"]["independent_review"])
        self.assertIn("复核未完成", result["notice"])
        group, = result["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertFalse(group["summary"]["text"])
        self.assertNotIn("verified_steps", group)
        self.assertIn("档案室", group["candidate_steps"][0]["text"])
        verify_group_locations(group, catalog)

    def test_unfinished_section_stays_in_preview_and_the_unanswered_question_is_named(self):
        question = "资料移交时会交到哪儿？原件交给谁？"
        a = source(1, "第1条", "登记后交到前台。", 1, chapter="资料移交")
        b = source(2, "第2条", "原件交给档案室。", 2, chapter="资料移交")
        packet = Packet.build([ParentBlock((a,)), ParentBlock((b,), whole=False)])

        def respond(payload, call):
            if call == 1:
                return decision("COMPLETE", [{"target": "T1", "answer": "前台", "proof": ["P1.1"]},
                                             {"target": "T2", "answer": "档案室", "proof": ["P2.1"]}])
            return {"status": "COMPLETE", "missing": "", "supported": ["A1", "A2"], "separate": False,
                    "bindings": {f"A{i}": {"target": f"T{i}", "kind": "RULE", "facts": [], "proof": [f"P{i}.1"]}
                                 for i in (1, 2)}}

        catalog = Catalog([a, b], {question: [a, b]})
        with patch("v2_pipeline.manual_library.parent_reader._initial_packet", return_value=(packet, {})):
            result = ParentReader(condition_witnesses=True).ask(catalog, Client(respond), question)
        group, = result["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertIn("原件交给谁", result["notice"])
        self.assertEqual([i["snippet"] for i in group["items"]], [a["text"]])
        self.assertEqual(len(result["review_passages"]), 2)
        verify_group_locations(group, catalog)

        # A continuation in the same section on the very same page is still useful to read.
        for change, keep in (({}, True), ({"snapshot_id": "other"}, False), ({"chapter": "资料销毁"}, False)):
            with self.subTest(change=change):
                other = {**b, "page": 1, "article_no": a["article_no"], **change}
                packet = Packet.build([ParentBlock((a,)), ParentBlock((other,), whole=False)])
                catalog = Catalog([a, other], {question: [a, other]})
                with patch("v2_pipeline.manual_library.parent_reader._initial_packet", return_value=(packet, {})):
                    result = ParentReader(condition_witnesses=True).ask(catalog, Client(respond), question)
                group, = result["groups"]
                self.assertEqual(group["completeness"], "PARTIAL")
                self.assertEqual(len(group["items"]), 2 if keep else 1)
                self.assertFalse(group["summary"]["text"])
                verify_group_locations(group, catalog)

    def test_cited_table_requires_column_and_target_checks(self):
        question = "窗口安排中申领要去哪个窗口？退换在哪儿办理？"
        for mode in ("correct", "swapped", "unread"):
            with self.subTest(mode=mode):
                catalog = Catalog([self.header, *self.rows], {question: self.rows})

                def reply(payload, call):
                    one, two = proof(payload, "| 申领 |"), proof(payload, "| 退换 |")
                    if call == 1:
                        self.assertEqual(list(payload["targets"]), ["T1", "T2"])
                        return decision("COMPLETE", [{"target": "T1", "answer": "甲", "proof": [one]},
                                                     {"target": "T2", "answer": "乙", "proof": [two]}])
                    self.assertEqual(payload["table_rows"][one]["cells"]["窗口"], "甲")
                    return {"status": "COMPLETE", "missing": "", "supported": ["A1", "A2"],
                            "used_proofs": {"A1": [one], "A2": ["P99.1" if mode == "unread" else two]},
                            "checked_targets": {"A1": "T1", "A2": "T1" if mode == "swapped" else "T2"}}

                result = ParentReader(condition_witnesses=True).ask(catalog, Client(reply), question)
                self.assertEqual(result["reader"]["model_calls"], 2)
                self.assertEqual(result["groups"][0]["completeness"], "COMPLETE" if mode == "correct" else "PARTIAL")


class DirectReviewTests(unittest.TestCase):
    def setUp(self):
        self.request = {"asks": {"T1": "如何开启", "T2": "如何关闭"}, "available": ["P1.1", "P1.2"],
                        "source": {"original": [{"P1.1": "Select the check box."}, {"P1.2": "Clear the check box."},
                                                {"P2.1": "The reference is here."}]},
                        "stated_facts": {"Q1": "已连接设备"}}
        self.claims = {"A1": {"proof": ["P1.1"]}, "A2": {"proof": ["P1.2"]}}
        self.verdict = {"status": "COMPLETE", "missing": "", "checks": {
            "T1": {"proof": ["P1.1"], "kind": "RULE", "finding": "选中", "quote": "Select the check box", "facts": []},
            "T2": {"proof": ["P1.2"], "kind": "CASE", "finding": "清除", "quote": "Clear the check box", "facts": ["Q1"]}}}

    def test_both_findings_have_authorized_source_text(self):
        verified, status = direct_review.verify(self.verdict, self.request, self.claims)
        self.assertEqual(status, "COMPLETE")
        self.assertEqual(verified["T2"]["need"], "如何关闭")

    def test_unguarded_model_cannot_self_certify_its_quotation(self):
        cases = [{"quote": "Select the check box"}, {"quote": "Invented words"}, {"kind": "NEED_FACT"},
                 {"kind": "UNPROVEN"}, {"facts": ["Q7"]}, {"proof": ["P2.1"], "quote": "The reference"}]
        original = self.verdict["checks"]["T2"]
        for change in cases:
            with self.subTest(change=change):
                self.verdict["checks"]["T2"] = {**original, **change}
                _, status = direct_review.verify(self.verdict, self.request, self.claims)
                self.assertNotEqual(status, "COMPLETE")
        del self.verdict["checks"]["T2"]
        self.assertNotEqual(direct_review.verify(self.verdict, self.request, self.claims)[1], "COMPLETE")

    def test_copying_one_result_cannot_cover_another_disjoint_claim(self):
        self.verdict["checks"]["T2"] = dict(self.verdict["checks"]["T1"])
        self.assertNotEqual(direct_review.verify(self.verdict, self.request, self.claims)[1], "COMPLETE")

    def test_paraphrase_punctuation_and_uncited_ids_are_not_another_answer(self):
        for keys, quote in ((["P1.1"], "Select the check box."), (["P1.1"], "Select the check  box"),
                            (["P1.2"], "."), (["P1.2", "P1.1"], "Clear")):
            with self.subTest(quote=quote):
                self.verdict["checks"]["T2"].update(proof=keys, quote=quote)
                merged = {"A1": {"proof": ["P1.1"]}}
                self.assertNotEqual(direct_review.verify(self.verdict, self.request, merged)[1], "COMPLETE")

    def test_unparsed_trailing_request_never_disappears_in_the_merged_review(self):
        row = source(1, "", "登记用绿，注销用红。", 1)
        packet = Packet.build([ParentBlock((row,))])
        claim = {"A1": {"proof": ["P1.1"]}}
        review = {"question": "登记时用哪种颜色？注销时用哪种颜色？请一并列出有效期。",
                  "candidate_proofs": {"A1": ["P1.1"]}, "stated_facts": {}}
        doc, _ = direct_review.prepare(packet, claim, review, ("COMPLETE", "PARTIAL"))
        self.assertEqual(doc["asks"]["T3"], "请一并列出有效期。")
        self.assertNotEqual(direct_review.verify(self.verdict, doc, claim)[1], "COMPLETE")

    def test_unrelated_manual_claims_cannot_be_collapsed_into_one_source(self):
        a = source(1, "", "提交收据。", 2, chapter="领取")
        b = source(2, "", "换领凭证。", 3, chapter="换领")
        packet = Packet.build([ParentBlock((a,)), ParentBlock((b,))])
        q = {"question": "领取要交什么？换领交什么？要在哪里办？", "stated_facts": {}, "unchecked": []}
        merged = {"A1": {"proof": ["P1.1", "P2.1"]}}
        self.assertIsNone(direct_review.prepare(packet, merged, q, ("COMPLETE", "PARTIAL")))

    def test_two_conclusions_using_the_same_line_are_not_a_merged_claim(self):
        row = source(1, "", "Enabling the option exports a single copy.", 1)
        packet = Packet.build([ParentBlock((row,))])
        claims = {"A1": {"proof": ["P1.1"]}, "A2": {"proof": ["P1.1"]}}
        q = {"question": "开启后会怎样？未获批准可以开启吗？"}
        self.assertIsNone(direct_review.prepare(packet, claims, q, ("COMPLETE", "PARTIAL")))

    def test_incomplete_fragment_can_warn_about_a_limit_but_cannot_be_evidence(self):
        a = source(1, "", "登记用绿，注销用红。", 1)
        b = source(2, "", "仅限已批准的登记", 2)
        packet = Packet.build([ParentBlock((a,)), ParentBlock((b,), whole=False)])
        claims = {"A1": {"proof": ["P1.1", "P2.1"]}}
        q = {"question": "登记时用哪种颜色？注销时用哪种颜色？",
             "candidate_proofs": {"A1": ["P1.1", "P2.1"]}, "stated_facts": {}}
        review, _ = direct_review.prepare(packet, claims, q, ("COMPLETE", "PARTIAL"))
        self.assertEqual(review["fragments"], {"P2.1": b["text"]})
        self.assertEqual(review["available"], ["P1.1"])
        for usage in ({}, {"P2.1": "REQUIRED"}, {"P2.1": "UNCLEAR"}):
            verdict = {**self.verdict, "fragment_use": usage}
            self.assertEqual(direct_review.verify(verdict, {**self.request, "fragments": review["fragments"]},
                                                  self.claims), ({}, "PARTIAL"))
        foreign = {**b, "snapshot_id": "different"}
        packet = Packet.build([ParentBlock((a,)), ParentBlock((foreign,), whole=False)])
        self.assertIsNone(direct_review.prepare(packet, claims, q, ("COMPLETE", "PARTIAL")))

    def test_single_merged_draft_requires_a_real_quote_for_each_request(self):
        question = "登记时用哪种颜色？注销又用哪个颜色？"
        row = source(1, "第1条", "Use green for registration and red for cancellation.", 6, chapter="Color labels")
        for actual in (True, False):
            with self.subTest(actual=actual):
                catalog = Catalog([row], {question: [row]})

                def respond(payload, call):
                    if call == 1:
                        return decision("COMPLETE", [{"answer": "可用绿色", "proof": [proof(payload, "Use green")]}])
                    self.assertNotIn("draft", payload)
                    key, = payload["available"]
                    self.assertEqual(set(payload["asks"]), {"T1", "T2"})
                    return {"status": "COMPLETE", "missing": "", "checks": {
                        "T1": {"kind": "RULE", "facts": [], "proof": [key],
                               "quote": "green for registration", "finding": "用绿色标识登记"},
                        "T2": {"kind": "RULE", "facts": [], "proof": [key],
                               "quote": "red for cancellation" if actual else "purple", "finding": "用红色标识注销"}}}

                result = ParentReader(condition_witnesses=True).ask(catalog, Client(respond), question)
                self.assertEqual(result["reader"]["model_calls"], 2)
                group, = result["groups"]
                self.assertEqual(group["completeness"], "COMPLETE" if actual else "PARTIAL")
                verify_group_locations(group, catalog)
                if actual:
                    self.assertEqual([s["need"] for s in group["steps"]], ["登记时用哪种颜色？", "注销又用哪个颜色？"])
                    self.assertEqual([s["focus_quote"] for s in group["steps"]], ["green for registration", "red for cancellation"])
                    self.assertNotIn("红色标识", group["summary"]["text"])

    def test_short_focus_never_overwrites_the_governing_prohibition(self):
        question = "登记用绿色行吗？注销用红色行吗？"
        for text, phrases in (("未经批准不得用绿色登记或用红色注销。", ["用绿色登记", "用红色注销"]),
                              ("Do not use green for registration or red for cancellation.",
                               ["green for registration", "red for cancellation"])):
            with self.subTest(text=text):
                row = source(1, "第1条", text, 6, chapter="Color labels")
                catalog = Catalog([row], {question: [row]})

                def respond(payload, call):
                    if call == 1:
                        return decision("COMPLETE", [{"answer": "限制", "proof": ["P1.1"]}])
                    return {"status": "COMPLETE", "missing": "", "checks": {
                        f"T{i}": {"kind": "RULE", "facts": [], "proof": ["P1.1"],
                                  "quote": phrase, "finding": f"第{i}项不允许"}
                        for i, phrase in enumerate(phrases, 1)}}

                result = ParentReader(condition_witnesses=True).ask(catalog, Client(respond), question)
                group, = result["groups"]
                self.assertEqual(group["completeness"], "COMPLETE")
                self.assertEqual([s["text"] for s in group["steps"]], [text, text])
                self.assertEqual(group["summary"]["text"], text + " [S1]")
                verify_group_locations(group, catalog)

    def test_shorter_copy_of_one_answer_cannot_cover_an_unrelated_ask(self):
        self.verdict["checks"]["T2"].update(proof=["P1.1"], quote="the check box")
        merged = {"A1": {"proof": ["P1.1"]}}
        self.assertNotEqual(direct_review.verify(self.verdict, self.request, merged)[1], "COMPLETE")
