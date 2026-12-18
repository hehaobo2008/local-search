"""Evidence scope is per independently verified request, never per model-generated sentence."""

import unittest

from v2_pipeline.manual_library.condition_review import anchored_targets, question_targets, unresolved_parent
from v2_pipeline.manual_library.parent_blocks import ParentBlock
from v2_pipeline.manual_library.parent_reader import (
    Packet, ParentReader, _printed_rule_frames, _restore_introductions, _with_section_titles,
)
from v2_pipeline.manual_library.verification.run_questions import verify_group_locations
from v2_pipeline.manual_library.tests.test_parent_reader import Catalog, Client, decision, proof, source


class IndependentQuestionTests(unittest.TestCase):
    question = "如何申请借阅？存档时要交给谁？"

    def ask(self, *, first="COMPLETE", separate=True, targets=("T1", "T2"),
            revision="snapshot", question=None, missing_reference=False, extra=False,
            duplicate=False, drop_second=False, chapters=("借阅", "存档")):
        question = question or self.question
        clause = "借阅请填写登记表。" + ("应按本手册第6.2.3条执行。" if missing_reference else "")
        rows = [source(1, "第1条", clause, 2, chapter=chapters[0]),
                source(2, "第2条", "存档时交给档案员。", 5, chapter=chapters[1], snapshot_id=revision)]
        catalog = Catalog(rows, {question: rows})

        def respond(payload, call):
            keys = [proof(payload, text) for text in ("填写登记表", "交给档案员")]
            selected = [[keys[0]], [keys[1]]]
            if extra:
                selected[0].append(keys[1])
            if missing_reference:
                selected[0].append(proof(payload, "应按本手册第6.2.3条执行"))
            if call == 1:
                lines = [{"answer": row["text"], "proof": proof_ids, "target": target}
                         for row, target, proof_ids in zip(rows, ("T1", "T2"), selected)]
                if duplicate:
                    lines[1] = {**lines[0], "target": "T2"}
                return decision(first, lines[:1] if drop_second else lines)
            self.assertNotIn("draft", payload)
            bindings = {f"A{n}": {"target": t, "kind": "RULE", "facts": [], "proof": ids}
                        for n, (t, ids) in enumerate(zip(targets, selected), 1)
                        if f"A{n}" in payload["candidate_proofs"]}
            return {"bindings": bindings, "separate": separate, "supported": list(bindings),
                    "status": "COMPLETE", "missing": ""}

        answer = ParentReader(condition_witnesses=True).ask(catalog, Client(respond), question)
        self.assertEqual(answer["reader"]["model_calls"], 2)
        group, = answer["groups"]
        verify_group_locations(group, catalog)
        return group

    def test_independent_questions_keep_direct_quotes_from_two_chapters(self):
        group = self.ask()
        self.assertEqual(group["completeness"], "COMPLETE")
        self.assertEqual([s["text"] for s in group["steps"]], ["借阅请填写登记表。", "存档时交给档案员。"])

    def test_independence_requires_agreement_in_one_revision(self):
        for options in ({"first": "PARTIAL"}, {"separate": False}, {"targets": ("T2", "T1")},
                        {"targets": ("T1", "T1")}, {"targets": ("T1", "T9")},
                        {"revision": "old"}, {"extra": True}, {"missing_reference": True},
                        {"duplicate": True}, {"drop_second": True}):
            with self.subTest(options=options):
                self.assertEqual(self.ask(**options)["completeness"], "PARTIAL")

    def test_comparing_conditions_with_one_request_cannot_split_the_proof(self):
        question = "一份已经签收，另一份正在归档。分别怎么操作？"
        self.assertFalse(question_targets(question))
        self.assertEqual(self.ask(question=question)["completeness"], "PARTIAL")

    def test_two_stages_with_the_same_subject_cannot_exchange_roles(self):
        question = "如何申请借阅？这一步要交给谁？"
        group = self.ask(question=question, chapters=("申请借阅", "续期借阅"))
        self.assertEqual(group["completeness"], "PARTIAL")

    def test_a_short_question_inherits_its_leading_condition(self):
        question = "请假如何申请？如果临时取消，何时通知？"
        self.assertEqual(question_targets(question), {"T1": "请假如何申请？", "T2": "如果临时取消，何时通知？"})

class PrintedContextTests(unittest.TestCase):
    def test_only_an_anchored_question_can_split(self):
        rows = (source(1, "", "原始材料由管理员接收。", 1, chapter="材料归档"),)
        packet = Packet.build([ParentBlock(rows)])
        self.assertFalse(anchored_targets(packet, "如何办理？去哪里取？"))
        self.assertFalse(anchored_targets(packet, "还没核实材料归档是否完成。现在怎么办？找谁拿？"))
        self.assertTrue(anchored_targets(packet, "材料归档如何办理？去哪里取？"))
        unbounded = Packet.build([ParentBlock(rows, whole=False)])
        self.assertFalse(anchored_targets(unbounded, "材料归档如何办理？去哪里取？"))

    def test_branch_caption_is_kept_with_the_selected_passage_only(self):
        def row(n, text):
            return source(n, "", text, 1, line_start=n, line_end=n)
        rows = (row(1, "1）现场自取："), row(2, "携带收据领取。"),
                row(3, "2）邮寄："), row(4, "填写地址。"))
        packet = Packet.build([ParentBlock(rows)])
        self.assertFalse(_printed_rule_frames(packet))
        self.assertEqual(_printed_rule_frames(packet, branch_captions=True), {"P2.1": "P1.1", "P4.1": "P3.1"})
        claims = {"A1": {"proof": ["P4.1"]}}
        _restore_introductions(packet, claims, {"A1": ["P4.1"]})
        self.assertEqual(claims["A1"]["proof"], ["P4.1"])
        _restore_introductions(packet, claims, {"A1": ["P3.1", "P4.1"]})
        self.assertEqual(claims["A1"]["proof"], ["P3.1", "P4.1"])

    def test_parallel_numbered_steps_do_not_inherit_a_sibling_as_a_heading(self):
        for page in (1, 2):
            with self.subTest(page=page):
                rows = (source(1, "", "（1）检查信息，见图：", 1, line_start=1, line_end=1),
                        source(2, "", "（2）提交申请。", page, line_start=2, line_end=2))
                packet = Packet.build([ParentBlock(rows)])
                self.assertFalse(_printed_rule_frames(packet, branch_captions=True))

    def test_shared_heading_is_displayed_once_and_only_when_authenticated(self):
        for chapter in ("常规操作", "设备登记"):
            rows = (source(1, "", "设备登记", 1, kind="heading", chapter=chapter),
                    source(2, "", "填写编号。核对信息。", 2, chapter=chapter))
            claims = {"A1": {"proof": ["P2.1"]}, "A2": {"proof": ["P2.2"]}}
            mapped = _with_section_titles(Packet.build([ParentBlock(rows)]), claims)
            self.assertEqual(mapped["A1"]["proof"], ["P1.1", "P2.1"] if chapter == "设备登记" else ["P2.1"])
            self.assertEqual(mapped["A2"]["proof"], ["P2.2"])
            self.assertEqual(claims["A1"]["proof"], ["P2.1"])

    def test_case_cannot_ignore_a_condition_printed_only_in_a_parent_section(self):
        parent = source(1, "", "收件截止时间之前可以变更。", 1, chapter="资料管理")
        child = source(2, "", "变更由负责人确认。", 2, chapter="资料管理 / 变更办理")
        packet = Packet.build([ParentBlock((parent,)), ParentBlock((child,))])
        request = {"stated_facts": {"Q1": "尚未到截止时间"}}
        checked = {"bindings": {"A1": {"kind": "CASE", "facts": ["Q1"]}}}
        self.assertTrue(unresolved_parent(packet, {"A1": {"proof": ["P2.1"]}}, checked, request))
        self.assertFalse(unresolved_parent(packet, {"A1": {"proof": ["P1.1", "P2.1"]}}, checked, request))
