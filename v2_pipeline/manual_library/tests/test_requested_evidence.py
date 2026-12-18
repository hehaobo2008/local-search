import json
import unittest
from types import SimpleNamespace

from v2_pipeline.manual_library.cases import assemble_cases
from v2_pipeline.manual_library.requested_evidence import _bound_parts, recover_requirements, requested_parts


class Client:
    def __init__(self, response=None, interrupt=False):
        self.response, self.interrupt = response, interrupt
        self.payloads = []

    def generate(self, prompt, **opts):
        payload = json.loads(prompt.rsplit("\n", 1)[1])
        self.payloads.append(payload)
        result = self.response(payload) if callable(self.response) else self.response
        return SimpleNamespace(parsed=result, error="", invalid_reason="",
                               meta={"done_reason": "length"} if self.interrupt else {})


QUESTION = "把带子挂在哪里，谁来复核？"
PARTS = [{"id": "P1", "start": 0, "end": 7, "text": "把带子挂在哪里"},
         {"id": "P2", "start": 8, "end": 12, "text": "谁来复核"}]
PACKET = [{"id": "S3", "text": "带子挂在灰钩。随后扣紧卡簧。", "chapter": "挂放", "locator": "第2行"},
          {"id": "S4", "text": "带子系了结时，由乙班复核。", "location": "第5行"}]


def row(role, focus, *refs, when=""):
    return {"role": role, "refs": list(refs), "focus": focus, "when": when}


def lookup(p1, p2, *, mode="one_known"):
    client = Client({"scope_mode": mode, "by_request": {"P1": p1, "P2": p2}})
    return recover_requirements(client, QUESTION, PARTS, PACKET), client


OUTCOME = row("outcome", "挂在灰钩", "S3.1")
GAP = row("missing_rule", "谁来复核")


class RequestedEvidenceTests(unittest.TestCase):
    def test_fragments_inside_a_qualifier_cannot_turn_into_independent_requests(self):
        question = "我使用带蓝色边框的旧包装，交给谁？用哪张单？"
        stop = question.index("旧包装")
        next_part = question.index("用哪")
        pieces = [{"start": 0, "end": stop}, {"start": stop, "end": next_part},
                  {"start": next_part, "end": len(question)}]
        self.assertEqual(_bound_parts(question, pieces), [
            {"id": "P1", "text": question[:next_part], "start": 0, "end": next_part},
            {"id": "P2", "text": question[next_part:], "start": next_part, "end": len(question)}])

    def test_unsplit_or_failed_plan_preserves_each_explicit_question(self):
        questions = ["核准后还能退回吗？由哪个岗位办理？", "Who approves? Where can I check it?"]
        unsplit = Client(lambda p: {"parts": [{"first": 1, "last": len(p["tokens"])}]})
        for question in questions:
            for client in (unsplit, Client({}, interrupt=True)):
                with self.subTest(question=question, client=client):
                    parts = requested_parts(client, question)
                    self.assertEqual([p["id"] for p in parts], ["P1", "P2"])
                    self.assertEqual("".join(p["text"] for p in parts), question)
                    self.assertEqual(parts[0]["end"], parts[1]["start"])
        question = "Read https://example.org/file?type=archive and tell me where to send it."
        self.assertEqual(requested_parts(unsplit, question)[0]["text"], question)

    def test_question_only_selects_source_positions_with_repeated_words(self):
        def split(payload):
            tokens = list(payload["tokens"].values())
            comma = tokens.index("，") + 1
            return {"parts": [{"first": 1, "last": comma - 1}, {"first": comma + 1, "last": len(tokens) - 1}]}
        client = Client(split)
        question = "贴哪里，贴哪里？"
        parts = requested_parts(client, question)
        self.assertEqual([(p["text"], p["start"], p["end"]) for p in parts], [("贴哪里", 0, 3), ("贴哪里", 4, 7)])
        self.assertEqual(set(client.payloads[0]), {"question", "tokens"})

    def test_known_and_unknown_site_facts_stay_attached_to_the_actual_request(self):
        question = "表面温度为18℃，背面读数尚未测。该开哪个阀？谁登记？"

        def split(payload):
            tokens = list(payload["tokens"].values())
            stop = tokens.index("。") + 1
            end = tokens.index("？") + 1
            return {"parts": [{"first": 1, "last": stop, "role": "context"},
                              {"first": stop + 1, "last": end, "role": "request"},
                              {"first": end + 1, "last": len(tokens), "role": "context"}]}

        parts = requested_parts(Client(split), question)
        self.assertEqual([p["text"] for p in parts], ["表面温度为18℃，背面读数尚未测。该开哪个阀？", "谁登记？"])
        self.assertEqual("".join(p["text"] for p in parts), question)

    def test_embedded_question_in_an_unknown_site_fact_is_context(self):
        question = "箱子用来放什么还没查到。可以按手册开封吗？"

        def split(payload):
            tokens = list(payload["tokens"].values())
            end = tokens.index("。") + 1
            return {"parts": [{"first": 1, "last": end, "role": "context"},
                              {"first": end + 1, "last": len(tokens), "role": "request"}]}

        parts = requested_parts(Client(split), question)
        self.assertEqual([p["text"] for p in parts], [question])

    def test_uncovered_words_operators_and_failed_responses_fall_back_to_the_whole_question(self):
        clients = [Client({"parts": [{"first": 1, "last": 1}]}),
                   Client({"parts": [{"first": -1, "last": 2}]}), Client({}, interrupt=True),
                   Client(lambda p: {"parts": [{"first": 1, "last": 1},
                       {"first": len(p["tokens"]), "last": len(p["tokens"])}]})]
        for client in clients:
            with self.subTest(client=client):
                question = "A!=B"
                self.assertEqual(requested_parts(client, question), [{"id": "P1", "text": question, "start": 0, "end": 4}])

    def test_one_missing_result_preserves_the_other_and_its_original_location(self):
        prepared, client = lookup([OUTCOME, row("required_step", "扣紧卡簧", "S3.2")], [GAP])
        r1, r2, r3 = prepared["requirements"]
        self.assertEqual([r["id"] for r in (r1, r2, r3)], ["R1", "R2", "R3"])
        self.assertEqual((r1["need"], r1["source_focus"], r1["part_id"]), ("把带子挂在哪里", "挂在灰钩", "P1"))
        self.assertEqual(r2["supports"], [{"id": "S3", "key": "S3.2", "quote": "随后扣紧卡簧。"}])
        self.assertEqual((r3["part_id"], r3["need"], r3["state"], r3["supports"]), ("P2", "谁来复核", "missing_rule", []))
        self.assertEqual(prepared["locations"]["S3"], {"chapter": "挂放", "locator": "第2行"})
        self.assertFalse(prepared["verification_incomplete"])
        self.assertEqual(len(client.payloads), 1)
        self.assertNotIn("answer", client.payloads[0])

    def test_missing_terminal_never_turns_background_into_a_supported_answer(self):
        result, _ = lookup([row("premise", "带子", "S3.1")], [GAP])
        self.assertEqual([r["state"] for r in result["requirements"]], ["missing_rule", "missing_rule"])
        result, _ = lookup([row("required_step", "扣紧卡簧", "S3.2")], [GAP])
        self.assertEqual([(r["part_id"], r["state"]) for r in result["requirements"]],
                         [("P1", "grounded"), ("P1", "missing_rule"), ("P2", "missing_rule")])

    def test_literal_prerequisite_can_answer_a_question_asking_for_that_prerequisite(self):
        packet = [PACKET[0], {"id": "S4", "text": "由乙班复核后才能签收。"}]

        def reply(payload):
            if "shown" in payload:
                self.assertEqual(set(payload["requests"]), {"P2"})
                self.assertEqual(payload["shown"]["L1"]["proof"], [packet[1]["text"]])
                return {"P2": {"state": "answers_request", "lines": ["L1"]}}
            return {"scope_mode": "one_known", "by_request": {
                "P1": [OUTCOME], "P2": [row("premise", "由乙班复核", "S4.1")]}}

        result = recover_requirements(Client(reply), QUESTION, PARTS, packet)
        self.assertEqual([r["evidence_role"] for r in result["requirements"]], ["outcome", "outcome"])
        self.assertEqual(result["requirements"][1]["need"], "谁来复核")

    def test_combined_focus_must_be_contiguous_in_one_passage(self):
        valid = row("outcome", PACKET[0]["text"], "S3.1", "S3.2")
        result, _ = lookup([valid], [GAP])
        self.assertEqual([s["key"] for s in result["requirements"][0]["supports"]], ["S3.1", "S3.2"])
        noncontiguous = row("outcome", "带子挂在灰钩。" + PACKET[1]["text"], "S3.1", "S4.1")
        result, _ = lookup([noncontiguous], [GAP])
        self.assertEqual(result["unverified_parts"], ["P1"])

    def test_unknown_fact_requires_a_real_conditional_rule_and_unbound_scope_is_flagged(self):
        unknown = row("unknown_fact", "带子系了结时", "S4.1", when="带子系了结时")
        result, _ = lookup([OUTCOME], [unknown])
        r = result["requirements"][1]
        self.assertEqual((result["scope_mode"], r["state"], r["when"], r["supports"][0]["key"]),
                         ("unknown", "unknown_fact", "带子系了结时", "S4.1"))
        result, _ = lookup([{**OUTCOME, "when": "库外限定"}], [GAP])
        self.assertTrue(result["requirements"][0]["scope_unverified"])

    def test_malformed_reply_for_one_request_preserves_the_other_with_a_technical_gap(self):
        for invalid in [[], [row("outcome", "在白钩", "S3.1")], [row("outcome", "挂在灰钩", "S9.1")],
                        [row("unknown_fact", "未交代条件")], [row("missing_rule", "谁来复核", "S4.1")]]:
            with self.subTest(invalid=invalid):
                result, _ = lookup([OUTCOME], invalid)
                self.assertTrue(result["verification_incomplete"])
                self.assertEqual(result["unverified_parts"], ["P2"])
                self.assertEqual([(r["part_id"], r["state"]) for r in result["requirements"]], [("P1", "grounded")])

    def test_empty_packet_differs_from_an_interrupted_or_oversize_review(self):
        client = Client()
        empty = recover_requirements(client, QUESTION, PARTS, [])
        self.assertEqual([r["state"] for r in empty["requirements"]], ["missing_rule", "missing_rule"])
        self.assertFalse(client.payloads)
        interrupted = recover_requirements(Client(interrupt=True), QUESTION, PARTS, PACKET)
        self.assertTrue(interrupted["verification_incomplete"])
        self.assertFalse(interrupted["requirements"])
        self.assertTrue(recover_requirements(client, QUESTION, PARTS, PACKET * 10)["verification_incomplete"])
        self.assertFalse(client.payloads)

    def test_recovered_plan_works_with_actual_partial_card_assembler(self):
        def replies(payload):
            if "document" in payload:
                return {"additional": []}
            if "tasks" in payload:
                return {"R1": "挂在灰钩。"}
            return {"checks": {"R1": {"state": "matched", "answer_refs": ["A1"], "refs": ["S3.1"], "fact_span": ""},
                               "R2": {"state": "absent", "answer_refs": [], "refs": [], "fact_span": ""}}, "extra": []}
        prepared, _ = lookup([OUTCOME], [GAP])
        group, = assemble_cases(Client(replies), QUESTION, PACKET, [], prepared=prepared)
        self.assertFalse(group["complete"])
        self.assertEqual([(s["text"], s["source_keys"]) for s in group["verified_steps"]], [("带子挂在灰钩。", ["S3.1"])])
        self.assertIn("谁来复核", group["missing"])
