"""End-to-end card assembly boundaries with the two local decision calls scripted."""
import unittest
from unittest.mock import Mock, patch

from v2_pipeline.eval.contract import validate_answer_group
from v2_pipeline.manual_library.answers import ask, _citations, group_answer_lines
from v2_pipeline.manual_library.proof import _spans, citation_from_keys
from v2_pipeline.manual_library.scope_checks import different_model_in_section, stated_device


def hit(aid, text, doc="D", version="v1", kind="passage"):
    return {"article_id": aid, "doc_key": doc, "version_id": version, "doc_title": doc,
            "text": text, "locator": aid, "kind": kind}


def citation(sid, text, role="依据"):
    return {"id": sid, "role": role, "quote": text}


def card(citations, complete=True):
    summary = " ".join(c["quote"] + "[" + c["id"] + "]" for c in citations)
    return {"scope": "", "complete": complete, "answer": summary, "referenced_answer": summary,
            "missing": "缺少依据乙" if not complete else "", "citations": citations, "steps": []}


class AssemblyTests(unittest.TestCase):
    def test_printed_page_reference_stays_with_its_original_sentence(self):
        for separator, marker in (("", "(第17页)"), ("\r\n ", "（第 A-17 页）")):
            with self.subTest(separator=separator, marker=marker):
                before = "旧流程可参阅附件。" + separator + marker
                after = "\n新流程须归档。"
                text = before + after
                _, spans = _spans([{"id": "S1", "text": text}])
                self.assertEqual(citation_from_keys("S1", ["S1.1"], "", spans)["quote"], before)
                self.assertEqual(citation_from_keys("S1", ["S1.2"], "", spans)["quote"], after)

        opening = "（第17页）只适用于纸件。"
        _, spans = _spans([{"id": "S1", "text": "先准备材料。\n" + opening}])
        self.assertEqual(citation_from_keys("S1", ["S1.2"], "", spans)["quote"].strip(), opening)

    def setUp(self):
        self.catalog = Mock()
        self.catalog.search.return_value = [hit("A", "前提甲。")]
        self.client = Mock()
        self.seed = self.stub("plan_sources", {"status": "COMPLETE", "citations": [citation("S1", "前提甲。")]})
        self.stub("plan_question", {"facts": [], "needs": ["所求"], "queries": []})
        self.stub("requested_parts", [])
        self.stub("conditional_case", None)
        self.stub("attributed_case", None)
        self.stub("recall_continuations", [])
        self.stub("recover_requirements", {"requirements": []})
        self.stub("scan_document", {"rows": [], "scope": "whole", "units": []})
        self.expansion = self.stub("gather", [])
        self.plan = self.stub("prepare_requirements", {"requirements": [], "missing": ""})
        self.compose = self.stub("assemble_cases", [])

    def stub(self, name, value):
        p = patch("v2_pipeline.manual_library.answers." + name, return_value=value)
        self.addCleanup(p.stop)
        return p.start()

    def run_answer(self, question="Q"):
        result = ask(self.catalog, self.client, question)
        allowed = {r["article_id"] for r in result["candidates"]}
        self.assertEqual(validate_answer_group(result, allowed_item_ids=allowed), [])
        return result

    def test_new_condition_is_checked_even_for_apparently_complete_seed(self):
        self.expansion.return_value = [hit("N", "另一版", version="old"), hit("X", "另一册", "X"),
                                      hit("A", "前提甲。"), hit("B", "结果乙。")]
        self.compose.return_value = [card([citation("S1", "前提甲。"), citation("S2", "结果乙。")])]
        result = self.run_answer()
        self.assertEqual([p["location"] for p in self.plan.call_args.args[-1]], ["A", "B"])
        self.assertEqual(self.expansion.call_args.args[-1], ["A"])
        group, = result["groups"]
        self.assertEqual([(i["article_id"], i["hop"]) for i in group["items"]], [("A", 1), ("B", 2)])
        self.assertEqual(group["summary"]["cited_ids"], ["S1", "S2"])

    def test_seed_abstention_does_not_discard_independent_witness(self):
        self.seed.return_value = {"status": "NO_SUPPORT", "citations": []}
        self.expansion.return_value = [hit("B", "结果乙。")]
        self.compose.return_value = [card([citation("S2", "结果乙。")])]
        self.assertEqual(self.run_answer()["mode"], "single")

    def test_display_only_uses_authorized_verbatim_spans(self):
        for entries in ([citation("S9", "前提甲。")], [citation("S1", "错字")],
                        [citation("S1", "前提甲。"), citation("S1", "甲")]):
            self.compose.return_value = [card(entries)]
            self.assertEqual(self.run_answer()["mode"], "no_support")
        self.compose.return_value = [card([citation("S1", "前提甲。", "[S99]")])]
        item, = self.run_answer()["groups"][0]["items"]
        self.assertEqual(item["role_tag"], "原文依据")

    def test_optical_and_unbound_summary_references_cannot_publish_complete(self):
        self.catalog.search.return_value = [hit("A", "前提甲。", kind="optical")]
        self.compose.return_value = [card([citation("S1", "前提甲。")])]
        g, = self.run_answer()["groups"]
        self.assertEqual((g["completeness"], g["summary"]["text"]), ("PARTIAL", ""))
        self.assertIn("原页", g["missing_note"])
        self.catalog.search.return_value = [hit("A", "前提甲。")]
        self.compose.return_value[0]["referenced_answer"] = "结果 [S99]"
        self.assertEqual(self.run_answer()["groups"][0]["completeness"], "PARTIAL")

    def test_independent_evidence_and_related_only_are_separate(self):
        self.expansion.return_value = [hit("B", "结果乙。")]
        self.compose.return_value = [card([citation("S2", "结果乙。")], complete=False)]
        result = self.run_answer()
        self.assertEqual([i["article_id"] for i in result["review_passages"]], ["A", "B"])
        group, = result["groups"]
        self.assertEqual([i["article_id"] for i in group["items"]], ["B"])
        self.assertEqual(group["missing_note"], "缺少依据乙")

    def test_no_direct_rule_leaves_search_passages_available_without_an_answer_group(self):
        question = "配件多长时间更换？"
        self.stub("requested_parts", [{"id": "P1", "text": question}])
        fallback = self.stub("attributed_case", None)
        case = card([], complete=False)
        self.compose.return_value = [{**case, "missing_request_ids": ["P1"], "verified_steps": [],
                                      "missing": "现有引文缺少规定：" + question}]
        result = self.run_answer(question)
        fallback.assert_not_called()
        self.assertEqual(result["mode"], "no_support")
        self.assertFalse(result["groups"])
        self.assertIn(question, result["notice"])
        self.assertEqual([item["article_id"] for item in result["review_passages"]], ["A"])

    def test_unsupplied_rule_names_the_unanswered_request_with_no_topical_card(self):
        question = "备用锁的保修多久？"
        self.stub("requested_parts", [{"id": "P1", "text": question}])
        self.plan.return_value = {"requirements": [{"state": "missing_rule", "supports": []}]}
        answer = self.run_answer(question)
        self.assertEqual(answer["mode"], "no_support")
        self.assertIn("备用锁的保修多久", answer["notice"])
        self.assertIn("已核对的原文", answer["notice"])
        self.plan.return_value["verification_incomplete"] = True
        self.assertNotIn("备用锁的保修多久", self.run_answer(question)["notice"])

    def test_joint_absence_does_not_show_a_topical_passage_as_part_of_the_answer(self):
        parts = [{"id": "P1", "text": "钥匙什么颜色？"}, {"id": "P2", "text": "补配收多少钱？"}]
        self.stub("requested_parts", parts)
        self.seed.return_value = {"status": "PARTIAL", "citations": []}
        self.stub("recover_requirements", {"requirements": [
            {"part_id": "P1", "state": "grounded", "supports": ["S1.1"]},
            *({"part_id": p["id"], "state": "missing_rule", "explicit_gap": True, "supports": []} for p in parts),
        ]})
        self.compose.return_value = [card([citation("S1", "前提甲。")], complete=False)]
        result = self.run_answer("钥匙什么颜色？补配收多少钱？")
        self.assertEqual(result["mode"], "no_support")
        self.assertIn("钥匙什么颜色", result["notice"])
        self.assertIn("补配收多少钱", result["notice"])
        self.seed.return_value["citations"] = [citation("S1", "前提甲。")]
        self.assertEqual(self.run_answer("钥匙什么颜色？补配收多少钱？")["mode"], "group")

    def test_independently_checked_lines_survive_an_unlocated_omission_but_stay_partial(self):
        question = "谁负责收件？"
        body = "由窗口收件。"
        self.catalog.search.return_value = [hit("A", body)]
        _, spans = _spans([{"id": "S1", "text": body}])
        source = citation_from_keys("S1", ["S1.1"], "依据", spans)
        step = {"requirement": "L1", "need": question, "scope": "", "text": body,
                "source_keys": ["S1.1"], "source_ids": ["S1"]}
        self.stub("attributed_case", {**card([source]), "steps": [step], "verified_steps": [step]})
        for unanchored in (True, False):
            self.compose.return_value = [{**card([source], complete=False), "unresolved_conflict": True,
                                          "verified_steps": [], "unanchored_omission": unanchored}]
            group, = self.run_answer(question)["groups"]
            self.assertEqual(group["completeness"], "PARTIAL")
            self.assertFalse(group["summary"]["text"])
            self.assertEqual(group["verified_steps"], [step] if unanchored else [])

    def test_a_heading_that_only_introduces_a_list_cannot_be_complete(self):
        intro = "### 可领的用品："
        self.catalog.search.return_value = [hit("A", intro, kind="heading")]
        self.catalog.passage_outline.return_value = []
        self.compose.return_value = [card([citation("S1", intro)])]
        group, = self.run_answer()["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertIn("具体条目尚未核对", group["missing_note"])
        self.assertFalse(group.get("verified_steps"))

    def test_non_heading_list_intro_with_another_heading_is_not_a_complete_answer(self):
        intro = "以下情况可用："
        self.catalog.search.return_value = [hit("A", intro), hit("B", "其他资料", kind="heading")]
        self.compose.return_value = [card([citation("S1", intro), citation("S2", "其他资料")])]
        group, = self.run_answer()["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertIn("具体条目尚未核对", group["missing_note"])
        self.assertEqual(group.get("verified_steps", []), [])

    def test_citing_one_actual_item_can_complete_an_applicability_question(self):
        intro, item = "以下情况可用：", "纸质访客券"
        self.catalog.search.return_value = [hit("A", intro), hit("B", item)]
        self.compose.return_value = [card([citation("S1", intro), citation("S2", item)])]
        self.assertEqual(self.run_answer()["groups"][0]["completeness"], "COMPLETE")

    def test_standalone_article_number_in_older_index_cannot_support_a_complete_card(self):
        label = "第十二条"
        self.catalog.search.return_value = [hit("A", label)]
        self.seed.return_value = {"status": "NO_SUPPORT", "citations": []}
        self.compose.return_value = [card([citation("S1", label)])]
        group, = self.run_answer("谁签字？")["groups"]
        self.assertEqual(self.plan.call_args.args[-1][0]["kind"], "heading")
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertIn("正文依据", group["missing_note"])
        self.assertEqual(group["verified_steps"], [])

    def test_only_body_backed_facts_enter_verified_steps_even_if_model_approves_heading(self):
        body, heading = "由接收人登记。", "## 批准人"
        self.catalog.search.return_value = [hit("A", body), hit("B", heading, kind="heading")]
        _, spans = _spans([{"id": "S1", "text": body}, {"id": "S2", "text": heading, "kind": "heading"}])
        sources = [citation_from_keys(sid, [sid + ".1"], "依据", spans) for sid in ("S1", "S2")]
        lines = [
            {"requirement": "R1", "need": "登记人", "scope": "", "text": body, "source_ids": ["S1"], "source_keys": ["S1.1"]},
            {"requirement": "R2", "need": "批准人", "scope": "", "text": "由接收人批准。", "source_ids": ["S2"], "source_keys": ["S2.1"]},
        ]
        for complete in (True, False):
            with self.subTest(complete=complete):
                model_case = {**card(sources, complete=complete), "steps": lines if complete else [],
                              "verified_steps": lines}
                self.compose.return_value = [model_case]
                group, = self.run_answer("由谁登记，谁批准？")["groups"]
                self.assertEqual(group["completeness"], "PARTIAL")
                self.assertEqual(group["verified_steps"], lines[:1])
                self.assertEqual([i["snippet"] for i in group["items"]], [body, heading])
                if complete:
                    self.assertIn("正文依据", group["missing_note"])

    def test_unsourced_echo_of_the_request_cannot_be_published_as_an_answer(self):
        question = "接收人会签字吗？"
        for body, expected in [("接收人保管原件。", "PARTIAL"), (question, "COMPLETE")]:
            with self.subTest(body=body):
                self.catalog.search.return_value = [hit("A", body)]
                _, spans = _spans([{"id": "S1", "text": body}])
                source = citation_from_keys("S1", ["S1.1"], "依据", spans)
                step = {"requirement": "R1", "need": question, "scope": "", "text": question,
                        "source_ids": ["S1"], "source_keys": ["S1.1"]}
                self.compose.return_value = [{**card([source]), "steps": [step], "verified_steps": [step],
                                              "referenced_answer": question + " [S1]"}]
                group, = self.run_answer("手册原文是怎么写的？" + question)["groups"]
                self.assertEqual(group["completeness"], expected)
                if expected == "PARTIAL":
                    self.assertEqual(group["verified_steps"], [])
                    self.assertIn("重复了题面", group["missing_note"])

    def test_user_premise_alone_is_not_a_verified_result(self):
        premise, body = "我已经拿到收件回执。", "收件回执按月归档。"
        self.catalog.search.return_value = [hit("A", body)]
        _, spans = _spans([{"id": "S1", "text": body}])
        source = citation_from_keys("S1", ["S1.1"], "依据", spans)
        step = {"requirement": "R1", "need": "所求", "scope": "", "text": premise,
                "source_ids": ["S1"], "source_keys": ["S1.1"]}
        self.compose.return_value = [{**card([source], complete=False), "verified_steps": [step]}]
        group, = self.run_answer(premise + "更换受理窗口该怎么做？")["groups"]
        self.assertEqual(group["verified_steps"], [])
        self.assertEqual(group["items"][0]["snippet"], body)

    def test_same_displayed_evidence_is_listed_once_without_merging_distinct_citations(self):
        row = {"scope": "", "text": "由受理人留存。", "source_keys": ["S1.1"]}
        other = {**row, "source_keys": ["S2.1"]}
        group = {"completeness": "COMPLETE", "steps": [row, dict(row, need="最后由谁留存"), other]}
        self.assertEqual(group_answer_lines(group), ["由受理人留存。 [S1.1]", "由受理人留存。 [S2.1]"])

    def test_wrong_model_sources_move_to_review_instead_of_authorizing_a_claim(self):
        actual = dict(hit("A", "把柜门交接给值班员。"), chapter="两种档柜 / RT-310 档柜")
        other = dict(hit("B", "贴黄色标签。"), chapter="RT-210 和 RT-310 / RT-210 档柜 / 入库")
        self.catalog.search.return_value = [actual, other]
        question = "我这台型号为RT-310，档柜怎么交接？"
        self.compose.return_value = [card([citation("S2", other["text"])])]
        answer = self.run_answer(question)
        self.assertEqual(answer["mode"], "no_support")
        self.assertIn("其他型号", answer["notice"])
        self.assertEqual(answer["review_passages"][-1]["role_tag"], "其他型号的原文")

        self.compose.return_value = [card([citation("S1", actual["text"]), citation("S2", other["text"])])]
        group, = self.run_answer(question)["groups"]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertEqual([entry["article_id"] for entry in group["items"]], ["A"])

    def test_explicit_current_model_only_and_deepest_scope_for_same_family(self):
        target = stated_device("当前使用的型号为ＲＴ－３１０，应该怎么交接？")
        self.assertEqual(target, ("rt-", "310"))
        self.assertTrue(different_model_in_section(target, "RT-310 和 RT-210 / RT-210 设置"))
        self.assertFalse(different_model_in_section(target, "RT-210 / RT-310 设置"))
        self.assertFalse(different_model_in_section(target, "除 RT-210 以外的机型"))
        self.assertFalse(different_model_in_section(target, "S-100 支架"))
        self.assertIsNone(stated_device("我不清楚我这台是RT-310，怎么交接？"))
        self.assertIsNone(stated_device("我这台是RT-310，和RT-210有什么区别？"))

    def test_read_failure_is_distinct_from_no_applicable_evidence(self):
        self.plan.return_value = {"requirements": [], "missing": "必要条件清单未完整生成"}
        self.assertIn("未完整生成", self.run_answer()["notice"])
        self.catalog.search.return_value = []
        self.assertEqual(self.run_answer()["mode"], "no_support")

    def test_unauthorized_seed_id_or_moved_quote_is_rejected(self):
        packet = [{"id": "S1", "text": "甲"}, {"id": "S2", "text": "乙"}]
        for invalid in (citation("S2", "甲"), citation("S9", "乙"), citation("S1", "")):
            self.assertEqual(_citations({"citations": [invalid]}, packet), [])
