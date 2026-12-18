"""Independent obligation planning and per-card verification contracts."""
import json
import unittest
from types import SimpleNamespace

from v2_pipeline.manual_library.obligations import check_answer, prepare_requirements, verify_case


class Client:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.calls = []

    def generate(self, prompt, **options):
        self.calls.append(json.loads(prompt.rsplit("\n", 1)[1]))
        parsed = next(self.replies)
        return SimpleNamespace(parsed=parsed, error=None, invalid_reason=None, meta={})


PACKET = [
    {"id": "S1", "text": "圆片放入上格。", "chapter": "装入", "locator": "第2行"},
    {"id": "S2", "text": "上格放好后扣住格门。", "chapter": "收尾", "location": "第7行"},
    {"id": "S3", "text": "方片放入下格。", "chapter": "装入", "location": "第3行"},
]
QUESTION = "我手中是圆片，整个收放操作怎样完成？"
ANSWER = "先将圆片放入上格，再扣住格门。"


def requirement(need, *refs, when="", state="grounded"):
    return {"need": need, "refs": list(refs), "when": when, "state": state}


def plan(*rows, mode="one_known"):
    return {"scope_mode": mode, "requirements": list(rows)}


def checked(state, *refs, answer_key="", fact=""):
    return {"state": state, "refs": list(refs), "answer_refs": [answer_key] if answer_key else [], "fact_span": fact}


def audit(*rows, extra=()):
    return {"checks": {f"R{i}": row for i, row in enumerate(rows, 1)}, "extra": list(extra)}


STEPS = plan(requirement("放入正确格位", "S1.1", when="圆片"), requirement("扣门", "S2.1"))
STEP1 = checked("matched", "S1.1", answer_key="A1")
STEP2 = checked("matched", "S2.1", answer_key="A2")


class ObligationsTest(unittest.TestCase):
    def test_planning_has_no_answer_and_citations_are_exact(self):
        client = Client(STEPS, audit(STEP1, STEP2), audit(STEP1, checked("absent")))
        prepared = prepare_requirements(client, QUESTION, {"facts": ["圆片", "外来的猜测"]}, PACKET)
        self.assertNotIn("answer", client.calls[0])
        self.assertNotIn("answer_parts", client.calls[0])
        self.assertEqual(client.calls[0]["hints"]["facts"], ["圆片"])
        self.assertEqual(client.calls[0]["locations"]["S1"], {"chapter": "装入", "locator": "第2行"})
        self.assertEqual(prepared["requirements"][1]["supports"],
                         [{"id": "S2", "key": "S2.1", "quote": "上格放好后扣住格门。"}])
        self.assertEqual(check_answer(client, QUESTION, prepared, ["S1", "S2"], "", ANSWER),
                         {"status": "complete", "missing": "", "supporting_ids": ["S1", "S2"],
                          "matches": {"R1": {"answer_refs": ["A1"], "source_keys": ["S1.1"]},
                                      "R2": {"answer_refs": ["A2"], "source_keys": ["S2.1"]}}})
        self.assertEqual(client.calls[1]["answer_parts"], {"A1": "先将圆片放入上格，", "A2": "再扣住格门。"})
        partial = check_answer(client, QUESTION, prepared, ["S1", "S2"], "", "将圆片放入上格。")
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["supporting_ids"], ["S1"])
        self.assertIn("扣门", partial["missing"])
        self.assertEqual(len(client.calls), 3)

    def test_matched_requires_actual_answer_span_and_authorized_independent_proof(self):
        for refs, key, permitted in [
            (["S1.1", "S2.1"], "A99", ["S1", "S2"]),
            (["S1.1"], "A1", ["S1"]),
            (["S3.1"], "A1", ["S1", "S2", "S3"]),
        ]:
            with self.subTest(refs=refs, key=key, permitted=permitted):
                client = Client(plan(requirement("前提和结果", "S1.1", "S2.1")),
                                audit(checked("matched", *refs, answer_key=key)))
                result = verify_case(client, QUESTION, {}, PACKET, permitted, "", ANSWER)
                self.assertNotEqual(result["status"], "complete")
                self.assertEqual(result["supporting_ids"], [])
                self.assertEqual(len(client.calls), 2)

    def test_schema_failure_or_overflow_never_means_manual_lacks_rule(self):
        for response in [
            None, plan(), plan(*[requirement("格位", "S1.1")] * 13), plan(requirement("未知键", "S9.1")),
            plan(requirement("无证据")), plan(requirement("没有规定", "S2.1", state="missing_rule")),
        ]:
            with self.subTest(response=response):
                client = Client(response)
                prepared = prepare_requirements(client, QUESTION, {}, PACKET)
                self.assertTrue(prepared["verification_incomplete"])
                result = check_answer(client, QUESTION, prepared, ["S1"], "", ANSWER)
                self.assertEqual(result["status"], "partial")
                self.assertNotIn("缺少规定", result["missing"])
                self.assertEqual(len(client.calls), 1)

    def test_missing_rule_and_unknown_fact_remain_distinct(self):
        client = Client(plan(requirement("材料", state="missing_rule")))
        result = verify_case(client, "格门用什么材料？", {}, PACKET, ["S1", "S2"], "", "颜色待定")
        self.assertEqual(result["status"], "unrelated")
        self.assertIn("现有引文缺少规定", result["missing"])
        self.assertEqual(len(client.calls), 1)
        reviewed = audit(checked("matched", "S1.1", "S3.1", answer_key="A1"))
        reviewed["source_test"] = {"requested": "放哪格", "state": "need_fact", "fact": "物件形状",
                                   "affected": ["R1"], "refs": ["S1.1", "S3.1"]}
        client = Client(plan(requirement("物件形状", "S1.1", "S3.1", state="unknown_fact"), mode="unknown"), reviewed)
        result = verify_case(client, "没看清形状，放哪格？", {}, PACKET, ["S1", "S3"], "", "上格")
        self.assertEqual(result["status"], "partial")
        self.assertIn("还需确认现场事实", result["missing"])
        self.assertFalse(result["supporting_ids"])
        client = Client(plan(requirement("物件形状", "S1.1", state="unknown_fact")))
        self.assertEqual(prepare_requirements(client, QUESTION, {}, PACKET)["scope_mode"], "unknown")

    def test_site_rule_must_answer_the_requested_property(self):
        reviewed = audit(checked("absent"))
        reviewed["source_test"] = {"requested": "用什么材料", "state": "no_rule", "fact": "", "affected": [], "refs": ["S1.1"]}
        for answer in ("需要确认形状", ""):
            with self.subTest(answer=answer):
                client = Client(plan(requirement("确认形状", "S1.1", "S3.1", state="unknown_fact"), mode="unknown"), reviewed)
                result = verify_case(client, "格门用什么材料？", {}, PACKET, ["S1", "S3"], "", answer)
                self.assertEqual(result, {"status": "unrelated", "missing": "现有引文缺少规定：用什么材料", "supporting_ids": []})
                self.assertEqual(len(client.calls), 2)

    def test_secondary_reader_resolves_a_missing_fact_mislabelled_by_first_reader(self):
        rows = plan(requirement("确定物件形状", state="missing_rule"), requirement("圆片位置", "S1.1"), mode="unknown")
        reviewed = audit(checked("absent"), checked("absent"))
        reviewed["source_test"] = {"requested": "放哪格", "state": "need_fact", "fact": "物件形状",
                                   "affected": ["R2"], "refs": ["S1.1"]}
        result = verify_case(Client(rows, reviewed), "放哪格？", {}, PACKET, ["S1"], "", "先确认形状")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["missing"], "还需确认现场事实：物件形状")

    def test_bound_line_still_requires_scope_and_every_visible_part_to_be_supported(self):
        prepared = prepare_requirements(Client(STEPS), QUESTION, {}, PACKET)
        prepared["displayed_parts"] = {"R1": ["A1"], "R2": ["A2"]}
        for state, extras, expected in [("matched", [], "complete"), ("contradicted", [], "partial"),
                                         ("matched", ["A2"], "partial")]:
            report = audit({"state": "matched", "fact_span": ""}, {"state": state, "fact_span": ""}, extra=extras)
            client = Client(report)
            result = check_answer(client, QUESTION, prepared, ["S1", "S2"], "", ANSWER)
            self.assertEqual(result["status"], expected)
            self.assertEqual(client.calls[0]["requirements"]["R2"]["candidate_answer"], {"A2": "再扣住格门。"})
            if expected == "partial":
                self.assertNotIn("R2", result.get("matches", {}))

    def test_unwritten_field_does_not_erase_another_directly_supported_answer(self):
        question = "圆片放哪格，格门用什么材料？"
        rows = plan(requirement("圆片位置", "S1.1"), requirement("格门材料", state="missing_rule"), mode="unknown")
        prepared = prepare_requirements(Client(rows), question, {}, PACKET)
        for req, part in zip(prepared["requirements"], ("圆片放哪格", "格门用什么材料")):
            req["part_text"] = part
        reviewed = audit(checked("matched", "S1.1", answer_key="A1"), checked("absent"))
        reviewed["source_test"] = {"requested": "用什么材料", "state": "no_rule", "fact": "",
                                   "affected": ["R2"], "refs": ["S1.1"]}
        verdict = check_answer(Client(reviewed), question, prepared, ["S1"], "", "圆片放入上格。")
        self.assertEqual(verdict["status"], "partial")
        self.assertEqual(verdict["supporting_ids"], ["S1"])
        self.assertIn("用什么材料", verdict["missing"])

    def test_bound_absence_uses_request_ids_and_excludes_topical_passages(self):
        question = "圆片放哪格，格门用什么材料？"
        rows = plan(requirement("圆片位置", "S1.1"), requirement("其他格位的动作", "S3.1"),
                    requirement("格门材料", state="missing_rule"), mode="unknown")
        prepared = prepare_requirements(Client(rows), question, {}, PACKET)
        prepared["requested_parts"] = [{"id": "P1", "text": "圆片放哪格"}, {"id": "P2", "text": "格门用什么材料？"}]
        for row, key in zip(prepared["requirements"], ("P1", "P2", "P2")):
            row["part_id"] = key
        report = audit(checked("matched", "S1.1", answer_key="A1"), checked("matched", "S3.1", answer_key="A2"),
                       checked("absent"))
        site = {"requested": "P2", "state": "no_rule", "fact": "", "affected": [], "refs": ["S3.1"]}
        report["source_test"] = site
        client = Client(report)
        result = check_answer(client, question, prepared, ["S1", "S3"], "", "圆片放入上格。方片放入下格。")
        self.assertEqual(client.calls[0]["requests"], {"P1": "圆片放哪格", "P2": "格门用什么材料？"})
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["missing_request_ids"], ["P2"])
        self.assertEqual(result["supporting_ids"], ["S1"])
        self.assertEqual(list(result["matches"]), ["R1"])
        for invalid in ({**site, "requested": "P9"}, {**site, "refs": []}):
            report["source_test"] = invalid
            result = check_answer(Client(report), question, prepared, ["S1", "S3"], "", "圆片放入上格。")
            self.assertNotIn("missing_request_ids", result)

    def test_only_known_case_may_exclude_alternative_in_whole_question_audit(self):
        rows = [requirement("圆片格位", "S1.1", when="圆片"), requirement("方片格位", "S3.1", when="方片")]
        for mode, question, expected in [("one_known", QUESTION, "complete"),
                                         ("compare", "圆片和方片各放哪个格？", "partial")]:
            with self.subTest(mode=mode):
                client = Client(plan(*rows, mode=mode), audit(STEP1, checked("other_scope", fact="圆片")))
                result = verify_case(client, question, {}, PACKET, ["S1", "S3"], "", ANSWER)
                self.assertEqual(result["status"], expected)

    def test_a_paraphrased_condition_cannot_waive_an_obligation(self):
        client = Client(plan(requirement("主事项", "S1.1"), requirement("仍要核对", "S2.1", when="我的猜测")),
                        audit(STEP1, checked("other_scope", fact="圆片")))
        result = verify_case(client, QUESTION, {}, PACKET, ["S1", "S2"], "", ANSWER)
        self.assertEqual(result["status"], "partial")

    def test_all_checks_required_and_unsupported_extra_blocks_completion(self):
        for response in [audit(STEP1), audit(STEP1, STEP2, extra=["A1"]),
                         {"checks": {"R1": STEP1, "R2": STEP2}, "verdict": "complete"}]:
            with self.subTest(response=response):
                client = Client(STEPS, response)
                result = verify_case(client, QUESTION, {}, PACKET, ["S1", "S2"], "", ANSWER)
                self.assertEqual(result["status"], "partial")

    def test_wrong_branch_cannot_borrow_coverage_from_correct_final_step(self):
        client = Client(STEPS, audit(checked("contradicted", "S1.1", answer_key="A1"), STEP2, extra=["A1"]))
        result = verify_case(client, QUESTION, {}, PACKET, ["S1", "S2"], "", "先放入下格，再扣住格门。")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["supporting_ids"], ["S2"])
        self.assertIn("不符", result["missing"])

    def test_full_gather_budget_and_longer_step_list_are_accepted(self):
        packet = [{"id": f"S{i}", "text": "字" * 479 + "。"} for i in range(1, 19)]
        rows = [requirement(f"项目{i}", f"S{i}.1") for i in range(1, 13)]
        client = Client(plan(*rows))
        prepared = prepare_requirements(client, QUESTION, {}, packet)
        self.assertEqual(len(prepared["requirements"]), 12)
        self.assertEqual(len(client.calls[0]["passages"]), 18)
        for bad in (packet + [{"id": "S19", "text": ""}], [{**packet[0], "text": "字" * 481}, *packet[1:]]):
            with self.subTest(size=len(bad)):
                self.assertTrue(prepare_requirements(Client(), QUESTION, {}, bad)["verification_incomplete"])


if __name__ == "__main__":
    unittest.main()
