import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from v2_pipeline.manual_library.answers import _citations, group_answer_lines
from v2_pipeline.manual_library.conditional_answers import _literal_known_guard, _user_facts, conditional_case
from v2_pipeline.manual_library.fact_checks import numerical_state


def paragraph(sid, text, kind="passage"):
    return {"id": sid, "location": sid, "chapter": "材料移交", "text": text, "kind": kind}


PACKET = [paragraph("S1", "若封套有灰纹且封口干燥，按以下方法移交。"),
          paragraph("S2", "把封套放到西格。接着领取留存联。"),
          paragraph("S3", "若封套没有灰纹，带回前台登记。"),
          paragraph("S4", "旁边另放空表。")]
QUERY = "封口干燥，但我没看清纹路，怎么移交？"
PROPOSAL = {"target": "P1", "guards": [{"key": "S1.1", "when": "封套有灰纹"}, {"key": "S1.1", "when": "封口干燥"}],
            "actions": ["S2.1", "S2.2"]}
OTHER = {"target": "P1", "guards": [{"key": "S3.1", "when": "封套没有灰纹"}], "actions": ["S3.1"]}


def response(**values):
    return SimpleNamespace(parsed=values, error=None, invalid_reason=None, meta={})


def judge(*facts, relation="direct"):
    return {"relation": relation, "facts": {f"G{i}": {"status": state, "focus": focus}
                                            for i, (state, focus) in enumerate(facts, 1)}}


def reader(branches, judgments, task="specific_case", concise=None):
    client = Mock()
    client.generate.side_effect = [response(branches=branches), response(task=task, rules={
        f"B{i}": r for i, r in enumerate(judgments, 1)}), response(**(concise or {}))]
    return client


class ConditionalTests(unittest.TestCase):
    def test_each_question_boundary_keeps_only_subsequent_assertions_as_facts(self):
        for mark in ("？", "?"):
            with self.subTest(mark=mark):
                question = f"旧标签能沿用吗{mark}新标签已校验。旧标签还需要核对吗{mark}"
                self.assertEqual(list(_user_facts(question).values()), ["新标签已校验"])

    def test_english_rule_does_not_turn_its_scheduled_result_into_a_question(self):
        conditions = ("no seal is present and the latch is closed", "no seal is present, or if the latch is closed")
        for condition in conditions:
            with self.subTest(condition=condition):
                original = f"If {condition}, the supervisor will inspect the return."
                packet = [paragraph("S1", original), paragraph("S2", "The supervisor records the review in the log.")]
                rule = {"target": "P1", "guards": [{"key": "S1.1", "when": original}], "actions": ["S2.1"]}
                model = reader([rule], [judge(("unknown", original))])
                result = conditional_case(model, "退件谁来检查？", packet)
                self.assertIn(condition, result["missing"])
                self.assertNotIn("supervisor will inspect", result["missing"])
                self.assertEqual(result["verified_steps"][0]["scope"], original)

    def test_only_the_observable_state_is_asked_when_the_original_puts_it_after_the_result(self):
        original = "两个窗口可以联办，只要均启用联合受理即可。"
        packet = [paragraph("S1", original), paragraph("S2", "由其中一个窗口出具回执。")]
        rule = {"target": "P1", "guards": [{"key": "S1.1", "when": original}], "actions": ["S2.1"]}
        model = reader([rule], [judge(("unknown", original))])
        result = conditional_case(model, "我这边应该由哪个窗口出具回执？", packet)
        self.assertIn("均启用联合受理", result["missing"])
        self.assertNotIn("两个窗口可以联办", result["missing"])
        self.assertEqual(result["verified_steps"][0]["scope"], original)
        self.assertEqual(result["verified_steps"][0]["source_keys"], ["S1.1", "S2.1"])

    def test_complete_list_intro_is_not_a_question_about_the_user(self):
        packet = [paragraph("S1", "### 可使用的设备如下：", "heading"),
                  paragraph("S2", "扫描座")]
        rule = {"target": "P1", "guards": [{"key": "S1.1", "when": "可使用的设备如下："}],
                "actions": ["S2.1"]}
        model = reader([rule], [])
        self.assertIsNone(conditional_case(model, "有哪些设备可用？", packet))
        self.assertEqual(model.generate.call_count, 1)

    def test_explicit_measurement_overrides_a_mismatched_model_judgment(self):
        packet = [paragraph("S1", "若进气压力不低于40 MPa且已完成登记，领取通行牌。")]
        rule = {"target": "P1", "guards": [
            {"key": "S1.1", "when": "进气压力不低于40 MPa"},
            {"key": "S1.1", "when": "已完成登记"}], "actions": ["S1.1"]}
        combined = judge(("given", "进气压力为36 MPa"), ("unknown", "已完成登记"))
        blocked = reader([rule], [combined])
        self.assertIsNone(conditional_case(blocked, "进气压力为36 MPa，怎么办理？", packet))
        inverse = judge(("ruled_out", "进气压力为40 MPa"), ("unknown", "已完成登记"))
        permitted = reader([rule], [inverse])
        partial = conditional_case(permitted, "进气压力为40 MPa，怎么办理？", packet)
        self.assertIn("已完成登记", partial["missing"])
        self.assertNotIn("进气压力", partial["missing"])

    def test_number_checks_require_unambiguous_field_unit_and_boundary(self):
        self.assertEqual(numerical_state("含盐量至多0.5%", ["含盐量为０.５０％"]), "given")
        self.assertEqual(numerical_state("温度高于-2.5°C", ["温度是-2.5°C"]), "ruled_out")
        self.assertEqual(numerical_state("面积不少于12m²", ["面积为13m2"]), "given")
        self.assertEqual(numerical_state("重量不少于40吨", ["重量为39吨"]), "ruled_out")
        self.assertEqual(numerical_state("重量不少于40吨", ["重量为39000kg"]), "ruled_out")
        self.assertEqual(numerical_state("重量不少于40吨", ["净重为39吨"]), "")
        for facts in (["重量为39000N"], ["重量为39吨", "重量为41吨"]):
            self.assertEqual(numerical_state("重量不少于40吨", facts), "unknown")

    def test_suffix_bounds_and_day_units_keep_their_exact_meaning(self):
        self.assertEqual(numerical_state("路线长度100公里以上", ["路线长度为100公里"]), "given")
        self.assertEqual(numerical_state("路线长度100公里以下", ["路线长度为101公里"]), "ruled_out")
        self.assertEqual(numerical_state("累计用时不少于10个工作日", ["累计用时是10工作日"]), "given")
        self.assertEqual(numerical_state("累计用时不少于10个工作日", ["累计用时为10个自然日"]), "unknown")

    def test_an_exact_fact_in_the_wrong_day_unit_cannot_decide_applicability(self):
        when = "累计用时不少于10个工作日"
        packet = [paragraph("S1", "若累计用时不少于10个工作日，交由主管复核。")]
        rule = {"target": "P1", "guards": [{"key": "S1.1", "when": when}], "actions": ["S1.1"]}
        model = reader([rule], [judge(("given", "累计用时为10个自然日"))])
        result = conditional_case(model, "累计用时为10个自然日，要不要复核？", packet)
        self.assertFalse(result["complete"])
        self.assertIn("工作日", result["missing"])

    def test_metric_units_and_compound_guards_respect_separate_fields(self):
        guard = "当库区面积0.25公顷及以上，且槽容量不足1立方米"
        area = "库区面积为2500m²"
        small = "槽容量为999升"
        large = "槽容量为1000 L"
        self.assertEqual(numerical_state(guard, [area, "库区面积是0.25ha", small]), "given")
        self.assertEqual(numerical_state(guard, [area, large]), "ruled_out")
        self.assertEqual(numerical_state(guard, [large]), "ruled_out")
        self.assertEqual(numerical_state(guard, [area]), "unknown")
        alternative = "槽容量不足1立方米或者液温高于−2.5摄氏度"
        self.assertEqual(numerical_state(alternative, [small]), "given")
        self.assertEqual(numerical_state(alternative, [large, "液温为-2.5℃"]), "ruled_out")
        self.assertEqual(numerical_state(alternative, [large, "液温为267K"]), "unknown")
        self.assertEqual(numerical_state(guard + "或液温高于2℃", [area, large, "液温为3℃"]), "unknown")
        self.assertEqual(numerical_state("槽容量2 万升以内", ["槽容量为20立方米"]), "given")
        self.assertEqual(numerical_state("槽容量2 万升以内", ["槽容量为20.001立方米"]), "ruled_out")

    def test_a_compound_guard_needs_both_readings_before_the_branch_is_settled(self):
        when = "样品体积不足1立方米且样品重量不超过20千克"
        packet = [paragraph("S1", "若" + when + "，放入内槽。")]
        rule = {"target": "P1", "guards": [{"key": "S1.1", "when": when}], "actions": ["S1.1"]}
        reader_claims_given = judge(("given", "样品体积为800升"))
        model = reader([rule], [reader_claims_given])
        result = conditional_case(model, "样品体积为800升，放哪里？", packet)
        self.assertFalse(result["complete"])
        self.assertIn("样品重量", result["missing"])
        self.assertIn(when, result["verified_steps"][0]["scope"])
        model = reader([rule], [reader_claims_given])
        self.assertIsNone(conditional_case(model, "样品体积为800升，样品重量是21000克，放哪里？", packet))

    def test_printed_range_keeps_inclusive_and_strict_bounds_across_layout_breaks(self):
        guard = "发酵液容量0.5 立\n方米以上、不足1立方米"
        for volume, want in ((499, "ruled_out"), (500, "given"), (999, "given"), (1000, "ruled_out")):
            with self.subTest(volume=volume):
                self.assertEqual(numerical_state(guard, [f"发酵液容量为{volume}升"]), want)
        alternative = guard + "或者储罐温度低于−2摄\n氏度"
        self.assertEqual(numerical_state(alternative, ["储罐温度为-3℃"]), "given")
        self.assertEqual(numerical_state(alternative, ["发酵液容量为1000升"]), "unknown")
        self.assertEqual(numerical_state("发酵液容量0.5立方米以上、不足1平方米", ["发酵液容量为700升"]), "")
        self.assertEqual(numerical_state("发酵液容量0.5立方米以上、超过1立方米", ["发酵液容量为700升"]), "")

    def test_uncertain_fact_and_two_scoped_actions_with_exact_citations(self):
        result = conditional_case(reader([PROPOSAL, OTHER], [
            judge(("unknown", "有灰纹"), ("given", "封口干燥")), judge(("unknown", "没有灰纹"))]), QUERY, PACKET)
        self.assertFalse(result["complete"])
        self.assertIn("核实", result["missing"])
        self.assertIn("有灰纹", result["missing"])
        self.assertNotIn("封口干燥", result["missing"])
        self.assertEqual([s["text"] for s in result["verified_steps"]], [
            "把封套放到西格。", "接着领取留存联。", "若封套没有灰纹，带回前台登记。"])
        self.assertEqual(result["verified_steps"][1]["source_keys"], ["S1.1", "S2.2"])
        self.assertEqual(_citations(result, PACKET), result["citations"])
        lines = group_answer_lines({"completeness": "PARTIAL", "missing_note": result["missing"],
                                    "verified_steps": result["verified_steps"]})
        self.assertIn("若封套有灰纹且封口干燥", lines[0])
        self.assertNotIn("带回前台", lines[1])
        self.assertIn("[S2.2]", lines[1])

    def test_only_explicit_side_returns_without_inventing_complement(self):
        result = conditional_case(reader([PROPOSAL], [judge(("unknown", "灰纹"), ("given", "封口干燥"))]), QUERY, PACKET)
        self.assertEqual(len(result["verified_steps"]), 2)
        self.assertNotIn("前台", str(result))

    def test_compact_question_separates_observable_input_from_result(self):
        packet = [paragraph("S1", "圆盒进入左格。"), paragraph("S2", "方盒进入右格。")]
        rules = [{"target": "P1", "guards": [{"key": f"S{i}.1", "when": p["text"]}], "actions": [f"S{i}.1"]}
                 for i, p in enumerate(packet, 1)]
        concise = {"mode": "alternatives", "fields": {"F1": {"criterion": "圆盒", "effect": "进入左格"},
                                                       "F2": {"criterion": "方盒", "effect": "进入右格"}}}
        # Rejecting a branch by citing only the manual gives no evidence about this particular box.
        result = conditional_case(reader(rules, [judge(("unknown", packet[0]["text"])),
                                                 judge(("ruled_out", packet[1]["text"]))], concise=concise),
                                  "我没看清它的形状，应该放哪里？", packet)
        self.assertEqual(result["missing"], "请先核实，当前是「圆盒」还是「方盒」？ [S1.1][S2.1]")
        self.assertEqual([s["text"] for s in result["verified_steps"]], [p["text"] for p in packet])

    def test_invalid_shortening_keeps_original_condition_in_question(self):
        packet = [paragraph("S1", "没有弧口的夹子放在侧边。")]
        rule = {"target": "P1", "guards": [{"key": "S1.1", "when": "没有弧口的夹子"}], "actions": ["S1.1"]}
        for criterion, effect in [("弧口", "放在侧边"), ("蓝色", "放在侧边"), ("没有弧口的夹子", "没有弧口的夹子放在侧边")]:
            concise = {"mode": "checks", "fields": {"F1": {"criterion": criterion, "effect": effect}}}
            result = conditional_case(reader([rule], [judge(("unknown", "没有弧口的夹子"))], concise=concise),
                                      "这个夹子放哪？", packet)
            self.assertIn("「没有弧口的夹子」是否成立", result["missing"])
            self.assertNotIn("蓝色", result["missing"])

    def test_a_handbook_result_cannot_itself_become_a_fact_to_confirm(self):
        text = "设备在移动端不允许导出原始图像。"
        packet = [paragraph("S1", text)]
        rule = {"target": "P1", "guards": [{"key": "S1.1", "when": text}], "actions": ["S1.1"]}
        model = reader([rule], [judge(("unknown", text))],
                       concise={"mode": "checks", "fields": {
                           "F1": {"criterion": text, "effect": text, "state": "unknown", "witness": ""}}})
        self.assertIsNone(conditional_case(model, "我用移动设备，能导出原始图像吗？", packet))

    def test_removing_a_printed_label_does_not_turn_the_rule_into_a_clarification(self):
        body = "情况特殊的申请人可以申请复核，但必须提前\n三天提交材料"
        packet = [paragraph("S1", "– B6f) " + body + "。")]
        guard = body.replace("\n", "")
        rule = {"target": "P1", "guards": [{"key": "S1.1", "when": guard}], "actions": ["S1.1"]}
        model = reader([rule], [judge(("unknown", guard))])
        self.assertIsNone(conditional_case(model, "我符合什么条件可以申请复核？", packet))

    def test_inapplicable_or_exploratory_conditions_are_not_treated_as_missing_facts(self):
        for judgment, task, question in [
                (judge(("given", "封套有灰纹"), ("given", "封口干燥")), "specific_case", "封套有灰纹，封口干燥，怎么移交？"),
                (judge(("ruled_out", "没有灰纹"), ("unknown", "干燥")), "specific_case", "封套没有灰纹，怎么移交？"),
                (judge(("unknown", "灰纹"), ("given", "封口干燥")), "general", QUERY),
                (judge(("unknown", "灰纹"), ("given", "封口干燥"), relation="other_request"), "specific_case", QUERY),
                (judge(("unknown", "灰纹"), ("given", "封口干燥"), relation="incomplete"), "specific_case", QUERY)]:
            with self.subTest(judgment=judgment, task=task):
                self.assertIsNone(conditional_case(reader([PROPOSAL], [judgment], task), question, PACKET))

    def test_second_read_does_not_ask_about_a_fact_the_user_already_supplied(self):
        client = reader([PROPOSAL], [judge(("unknown", "灰纹"), ("unknown", "封口干燥"))],
                        concise={"mode": "checks", "fields": {
                            "F1": {"state": "unknown", "witness": "", "criterion": "有灰纹", "effect": ""},
                            "F2": {"state": "given", "witness": "Q1", "criterion": "封口干燥", "effect": ""}}})
        result = conditional_case(client, QUERY, PACKET)
        self.assertFalse(result["complete"])
        self.assertIn("有灰纹", result["missing"])
        self.assertNotIn("封口干燥", result["missing"])
        self.assertIn("封口干燥", result["verified_steps"][0]["scope"])

    def test_phrase_quoted_from_question_or_uncertainty_does_not_establish_a_fact(self):
        for question in ["我不知道封套有没有灰纹，怎么移交？", "如果封套有灰纹，能不能移交？",
                         "我还没看清是否有灰纹，封口干燥时怎么交？"]:
            client = reader([PROPOSAL], [judge(("given", "有灰纹"), ("unknown", "封口干燥"))],
                            concise={"mode": "checks", "fields": {
                                "F1": {"state": "given", "witness": "有灰纹", "criterion": "有灰纹", "effect": ""},
                                "F2": {"state": "unknown", "witness": "", "criterion": "封口干燥", "effect": ""}}})
            result = conditional_case(client, question, PACKET)
            self.assertIn("有灰纹", result["missing"], question)
            self.assertFalse(result["complete"], question)

    def test_predicate_uncertainty_is_context_when_the_user_then_asks_an_action(self):
        source = "没看清封口是什么颜色，我该怎么移交？"
        parts = [{"id": "P1", "text": "没看清封口是什么颜色"}, {"id": "P2", "text": "我该怎么移交"}]
        client = reader([{**PROPOSAL, "target": "P2"}],
                        [judge(("unknown", "灰纹"), ("unknown", "封口干燥"))])
        result = conditional_case(client, source, PACKET, parts)
        self.assertEqual(result["conditional_requests"], ["我该怎么移交"])
        payload = json.loads(client.generate.call_args_list[0].args[0].rsplit("\n", 1)[1])
        self.assertEqual(payload["requests"], {"P2": "我该怎么移交"})

    def test_exact_guard_does_not_mistake_negated_or_hypothetical_mention_for_fact(self):
        guard = "若使用透明外壳的样件，则放入长格。"
        self.assertTrue(_literal_known_guard(guard, "这个使用透明外壳，怎么处理？"))
        for question in ("这个不使用透明外壳，怎么处理？", "如果使用透明外壳，怎么处理？",
                         "我不知道是否使用透明外壳，怎么处理？"):
            self.assertFalse(_literal_known_guard(guard, question))

    def test_known_condition_requires_every_written_prerequisite(self):
        condition = "若使用透明外壳，且封口干燥，则放入长格。"
        self.assertFalse(_literal_known_guard(condition, "这个使用透明外壳，怎么处理？"))
        self.assertTrue(_literal_known_guard("若使用透明外壳且封口干燥，则放入长格。",
                                            "已确认使用透明外壳且封口干燥，怎么处理？"))
        self.assertFalse(_literal_known_guard("若使用透明外壳，则放入长格。",
                                             "使用透明外壳这项还没做到，怎么处理？"))

    def test_compound_condition_stays_pending_when_only_one_part_is_known(self):
        original = "若使用透明外壳，且封口干燥，则放入长格。"
        packet = [paragraph("S1", original)]
        rule = {"target": "P1", "guards": [{"key": "S1.1", "when": original}], "actions": ["S1.1"]}
        client = reader([rule], [judge(("unknown", "封口干燥"))], concise={
            "mode": "checks",
            "fields": {"F1": {"state": "unknown", "criterion": "封口干燥", "effect": "放入长格", "witness": ""}},
        })
        result = conditional_case(client, "这个使用透明外壳，怎么处理？", packet)
        self.assertFalse(result["complete"])
        self.assertIn("封口干燥", result["missing"])
        self.assertEqual(result["verified_steps"][0]["scope"], original)

    def test_already_answerable_branch_falls_through_to_direct_answer(self):
        client = reader([PROPOSAL, OTHER], [judge(("unknown", "灰纹"), ("unknown", "封口干燥")),
                                            judge(("unknown", "没有灰纹"))],
                        concise={"mode": "checks", "fields": {
                            "F1": {"state": "given", "witness": "Q1", "criterion": "有灰纹", "effect": ""},
                            "F2": {"state": "given", "witness": "Q2", "criterion": "封口干燥", "effect": ""},
                            "F3": {"state": "unknown", "witness": "", "criterion": "没有灰纹", "effect": ""}}})
        self.assertIsNone(conditional_case(client, "封套有灰纹，封口干燥怎么移交？", PACKET))

    def test_source_connectives_are_preserved_even_if_model_splits_two_alternatives(self):
        packet = [paragraph("S1", "有纹或封口干燥的封套可以存放。"), PACKET[1]]
        rule = {**PROPOSAL, "guards": [{"key": "S1.1", "when": "有纹"}, {"key": "S1.1", "when": "封口干燥"}]}
        result = conditional_case(reader([rule], [judge(("unknown", "有纹"), ("unknown", "干燥"))]), "可以存放吗？", packet)
        self.assertEqual(result["verified_steps"][0]["scope"], "有纹或封口干燥的封套可以存放。")
        self.assertNotIn("且", result["verified_steps"][0]["scope"])

    def test_an_already_decisive_branch_is_not_replaced_by_an_unknown_branch(self):
        client = reader([PROPOSAL, OTHER], [judge(("unknown", "灰纹"), ("given", "封口干燥")),
                                            judge(("given", "没有灰纹"))])
        self.assertIsNone(conditional_case(client, "已确认没有灰纹且封口干燥，怎么移交？", PACKET))

    def test_no_rule_or_unbound_condition_cannot_be_rescued(self):
        for raw in [[], [{**PROPOSAL, "guards": [{"key": "S1.1", "when": "封套有黑纹"}]}],
                    [{**PROPOSAL, "actions": ["S9.1"]}], [{**PROPOSAL, "target": "P7"}]]:
            client = reader(raw, [])
            self.assertIsNone(conditional_case(client, QUERY, PACKET))
            self.assertEqual(client.generate.call_count, 1)

    def test_optical_or_heading_cannot_authorize_an_action(self):
        for kind in ["optical", "heading"]:
            packet = [PACKET[0], {**PACKET[1], "kind": kind}]
            self.assertIsNone(conditional_case(reader([PROPOSAL], []), QUERY, packet))

    def test_only_authorized_question_parts_and_independent_fact_confirmation(self):
        parts = [{"id": "P2", "text": "怎么移交"}, {"id": "P7", "text": "谁来监督"}]
        client = reader([{**PROPOSAL, "target": "P2"}], [judge(("unknown", "灰纹"), ("given", "封口干燥"))])
        result = conditional_case(client, QUERY, PACKET, parts)
        self.assertEqual(result["verified_steps"][0]["need"], "怎么移交")
        self.assertEqual(client.generate.call_count, 3)
        lookup = client.generate.call_args_list[0].kwargs["format_schema"]["properties"]["branches"]
        self.assertEqual(lookup["items"]["properties"]["target"]["enum"], ["P2"])

    def test_malformed_or_interrupted_read_has_no_conditional_advice(self):
        for payload in [response(task="specific_case", rules={}), response(task="specific_case", rules={"B1": None}),
                        SimpleNamespace(parsed={}, error=None, invalid_reason="cut", meta={})]:
            client = Mock()
            client.generate.side_effect = [response(branches=[PROPOSAL]), payload]
            self.assertIsNone(conditional_case(client, QUERY, PACKET))
