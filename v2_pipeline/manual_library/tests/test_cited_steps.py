"""Scripted model answers drive the actual case assembler, auditor and public result renderer."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from v2_pipeline.eval.contract import validate_answer_group
from v2_pipeline.manual_library.__main__ import _render
from v2_pipeline.manual_library.answers import _citations, ask
from v2_pipeline.manual_library.proof import _spans


class Responses:
    def __init__(self, plan, draft, checks, extra=(), interrupt=False):
        self.plan, self.draft = plan, draft
        self.audit = {"checks": checks, "extra": list(extra)}
        self.interrupt = interrupt

    def generate(self, prompt, format_schema, **options):
        fields = format_schema["properties"]
        if "scope_mode" in fields:
            response = self.plan
        elif "additional" in fields:
            response = {"additional": []}
        elif "checks" in fields:
            for rid, decision in self.audit["checks"].items():
                limit = fields["checks"]["properties"][rid]["properties"]["answer_refs"]["maxItems"]
                if len(decision["answer_refs"]) > limit:
                    raise AssertionError("This scripted audit cannot be emitted under the production grammar")
            response = self.audit
        elif all(k.startswith("R") for k in fields):
            response = self.draft
        else:
            raise AssertionError(fields)
        meta = {"done_reason": "length"} if "checks" in fields and self.interrupt else {}
        return SimpleNamespace(parsed=response, error="", invalid_reason="", meta=meta)


def req(need, *refs, when=""):
    return {"need": need, "when": when, "state": "grounded" if refs else "missing_rule", "refs": list(refs)}


def audit(state, answer=(), refs=(), fact=""):
    return {"state": state, "answer_refs": list(answer), "refs": list(refs), "fact_span": fact}


class CitedSteps(unittest.TestCase):
    def ask(self, text, requirements, draft, checks, *, extra=(), kind="passage", question="怎么移放和登记？",
            interrupt=False, mode="one_known"):
        catalog = Mock()
        catalog.search.return_value = [{"article_id": "d:v:p1", "doc_key": "d", "version_id": "v",
                                         "doc_title": "寄件台", "text": text, "locator": "第1行", "kind": kind}]
        client = Responses({"scope_mode": mode, "requirements": requirements}, draft, checks, extra, interrupt)
        with patch("v2_pipeline.manual_library.answers.plan_question", return_value={"needs": [question]}), \
                patch("v2_pipeline.manual_library.answers.plan_sources", return_value={"citations": []}), \
                patch("v2_pipeline.manual_library.answers.recall_continuations", return_value=[]), \
                patch("v2_pipeline.manual_library.answers.conditional_case", return_value=None), \
                patch("v2_pipeline.manual_library.answers.attributed_case", return_value=None), \
                patch("v2_pipeline.manual_library.answers.requested_parts", return_value=[]), \
                patch("v2_pipeline.manual_library.answers.recover_requirements", return_value={"requirements": []}), \
                patch("v2_pipeline.manual_library.answers.scan_document", return_value={"rows": [], "scope": "whole", "units": []}), \
                patch("v2_pipeline.manual_library.answers.gather", return_value=[]):
            result = ask(catalog, client, question)
        self.assertEqual(validate_answer_group(result, allowed_item_ids={"d:v:p1"}), [])
        return result

    def test_partial_keeps_only_independently_checked_text_and_exact_refs(self):
        question = "寄件先放哪，移走后由谁盖章？"
        result = self.ask("移入灰格。", [req("先放哪", "S1.1"), req("盖章人")], {"R1": "移入灰格。"},
                          {"R1": audit("matched", ["A1"], ["S1.1"]), "R2": audit("absent")}, question=question)
        g, = result["groups"]
        self.assertEqual((g["completeness"], g["summary"]), ("PARTIAL", {"status": "skipped", "text": "", "cited_ids": []}))
        self.assertEqual([(s["text"], s["source_keys"]) for s in g["verified_steps"]], [("移入灰格。", ["S1.1"])])
        lines = list(_render(result))
        self.assertIn("已核实　移入灰格。 [S1.1]", lines)
        self.assertTrue(any("依据不足" in line and "盖章人" in line for line in lines))

    def test_no_partial_step_from_extra_unmatched_tail_optical_or_interrupted_check(self):
        for draft, checked, extra, kind, interrupt in [
            ("移入灰格。", ["A1"], ["A1"], "passage", False),
            ("移入灰格。自动生效。", ["A1"], [], "passage", False),
            ("移入灰格。", ["A1"], [], "optical", False),
            ("移入灰格。", ["A1"], [], "passage", True),
        ]:
            with self.subTest(draft=draft, extra=extra, kind=kind, interrupt=interrupt):
                result = self.ask("移入灰格。", [req("存放", "S1.1")], {"R1": draft},
                                  {"R1": audit("matched", checked, ["S1.1"])}, extra=extra,
                                  kind=kind, interrupt=interrupt)
                g, = result["groups"]
                self.assertEqual((g["completeness"], g["summary"]["text"], g.get("verified_steps", [])), ("PARTIAL", "", []))

    def test_rejected_branch_in_same_passage_does_not_become_a_complete_or_verified_step(self):
        text = "蓝线按左键。绿线按右键。"
        draft = {"R1": "蓝线按左键。", "R2": "绿线按右键。"}
        reqs = [req("蓝线按键", "S1.1", when="蓝线"), req("绿线按键", "S1.2", when="绿线")]
        checks = {"R1": audit("matched", ["A1"], ["S1.1"]), "R2": audit("other_scope", fact="蓝线")}
        result = self.ask(text, reqs, draft, checks, question="蓝线按哪个键？")
        g, = result["groups"]
        self.assertEqual(g["completeness"], "PARTIAL")
        self.assertEqual([s["source_keys"] for s in g["verified_steps"]], [["S1.1"]])
        for state in ("absent", "contradicted"):
            checks["R2"] = audit(state, ["A1"], ["S1.2"])
            g, = self.ask(text, reqs, draft, checks, question="蓝线按哪个键？")["groups"]
            self.assertEqual(g.get("verified_steps"), [])
        checks["R2"] = audit("matched", ["A2"], ["S1.2"])
        g, = self.ask(text, reqs, draft, checks, question="蓝线绿线各按哪个键？", mode="compare")["groups"]
        self.assertEqual(g["completeness"], "COMPLETE")

    def test_unrecoverable_scope_never_becomes_an_unconditional_step(self):
        result = self.ask("移入灰格。", [req("存放", "S1.1", when="仅限加盖双章时")], {"R1": "移入灰格。"}, {})
        g, = result["groups"]
        self.assertEqual(g["completeness"], "PARTIAL")
        self.assertIn("适用条件未能回查", g["missing_note"])
        self.assertFalse(g["verified_steps"])

    def test_one_checked_line_can_have_more_than_five_parts_within_the_budget(self):
        text = "照章复核。"
        for count, complete in [(9, True), (99, False)]:
            draft = "核实，" * (count - 1) + "收妥。"
            checks = {"R1": audit("matched", [f"A{i}" for i in range(1, count + 1)], ["S1.1"])}
            g, = self.ask(text, [req("办理", "S1.1")], {"R1": draft}, checks)["groups"]
            self.assertEqual(g["completeness"] == "COMPLETE", complete)
            if not complete:
                self.assertFalse(g["verified_steps"])
                self.assertIn("预算", g["missing_note"])

    def test_repeated_sentence_and_noncontiguous_sources_use_exact_positions(self):
        text = "蓝线按左键。回到起点。绿线按右键。回到起点。"
        for keys, expected_snippet in [(["S1.3", "S1.4"], "绿线按右键。回到起点。"), (["S1.1", "S1.4"], "蓝线按左键。")]:
            with self.subTest(keys=keys):
                reqs = [req("步骤", *keys)]
                result = self.ask(text, reqs, {"R1": "处理并回到起点。"}, {"R1": audit("matched", ["A1"], keys)})
                g, = result["groups"]
                self.assertEqual(g["completeness"], "COMPLETE")
                item, = g["items"]
                self.assertEqual(item["snippet"], expected_snippet)
                _, source = _spans([{"id": "S1", "text": text}])
                self.assertEqual([(s["key"], s["start"], s["end"]) for s in item["segments"]],
                                 [(k, *source[k][2:]) for k in keys])
                segment_lines = [s for s in _render(result) if s.startswith("[S1.")]
                self.assertEqual(segment_lines, [f'[{s["key"]}] {s["quote"]}' for s in item["segments"]])

    def test_changed_offset_with_identical_text_is_not_authorized(self):
        source = [{"id": "S1", "text": "收好。收好。"}]
        entry = {"id": "S1", "role": "收尾", "quote": "收好。",
                 "segments": [{"key": "S1.2", "start": 0, "end": 3, "quote": "收好。"}]}
        self.assertEqual(_citations({"citations": [entry]}, source), [])
