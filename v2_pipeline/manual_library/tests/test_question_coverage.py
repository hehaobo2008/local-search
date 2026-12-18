import unittest
from unittest.mock import Mock, patch

from v2_pipeline.manual_library.answers import _combine_passages, _make_checklist
from v2_pipeline.manual_library.cases import _answer_lines
from v2_pipeline.manual_library.outcomes import check_outcomes


def row(index, body, version="v"):
    return {"article_id": f"d:{version}:p{index}", "doc_key": "d", "version_id": version,
            "snapshot_id": version, "text": body}


class QuestionCoverageTests(unittest.TestCase):
    def test_ordered_evidence_handles_two_paths_and_remains_in_snapshot(self):
        base = [row(6, "入口"), row(4, "值"), row(3, "不适用", "old")]
        new = [row(30, "收尾"), row(42, "其他")]
        block = [row(32, "必要校对"), row(30, "收尾"), row(9, "甲" * 9000)]
        result = _combine_passages(base, new, block)
        self.assertEqual([r["article_id"] for r in result], [f"d:v:p{i}" for i in (4, 6, 30, 32, 42)])

    def test_short_direct_steps_preserve_qualifier_and_ending(self):
        client = Mock()
        req = {"id": "R1", "part_id": "P1", "need": "转入", "when": "新件", "grounded": True,
               "quotes": ["新件先登记。", "转入后取回存根。"], "refs": ["S2"], "keys": ["S2.1","S2.3"]}
        line, = _answer_lines(client, "怎么处理新件", [req])
        self.assertEqual(line["text"], "新件先登记。\n转入后取回存根。")
        client.generate.assert_not_called()

    def test_a_question_fragment_is_not_displayed_as_an_applicability_condition(self):
        need = "最后由谁留存？"
        row = {"id": "R1", "part_id": "P1", "need": need, "when": need, "grounded": True,
               "quotes": ["由签收人员留存。"], "refs": ["S2"], "keys": ["S2.1"]}
        result, = _answer_lines(Mock(), "完成后，" + need, [row])
        self.assertEqual((result["scope"], result["text"]), ("", "由签收人员留存。"))

    def test_outcome_is_about_user_request_and_uses_precise_separate_spans(self):
        parts = [{"id": "P1", "text": "如何启用"}, {"id": "P2", "text": "谁能撤回"}]
        lines = [{"requirement": "R1", "scope": "", "text": "确认并取回。",
                  "source_ids": ["S1"], "source_keys": ["S1.1","S1.3"]}]
        witnesses = {"S1": {"quote": "批准。", "segments": [{"key": "S1.1", "quote": "批准。"},
                                                           {"key": "S1.3", "quote": "取回。"}]}}
        with patch("v2_pipeline.manual_library.outcomes.generate", return_value={
                "P1": {"state": "answers_request", "lines": ["R1"]},
                "P2": {"state": "different_request", "lines": ["R1"]}}) as g:
            missing = check_outcomes(Mock(), "如何启用及谁能撤回", parts, lines, witnesses)
        self.assertEqual(missing, ["谁能撤回"])
        self.assertEqual(g.call_args.args[2]["shown"]["R1"]["proof"], ["批准。", "取回。"])

    def test_second_reader_can_nominate_real_evidence_after_first_reader_misses_it(self):
        parts = [{"id": "P1", "text": "审批人"}]
        with patch("v2_pipeline.manual_library.answers.recover_requirements", return_value={"requirements": [
                {"state": "missing_rule", "supports": []}]}), patch(
                "v2_pipeline.manual_library.answers.prepare_requirements", return_value={"requirements": [
                {"state": "grounded", "supports": [{"id": "S3"}]}]}):
            result = _make_checklist(Mock(), "审批人是谁", parts, {}, [])
        self.assertEqual(result["requested_parts"], parts)
        self.assertEqual(result["requirements"][0]["supports"][0]["id"], "S3")
