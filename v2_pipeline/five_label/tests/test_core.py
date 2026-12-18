from unittest import TestCase

from v2_pipeline.five_label.core import (LABELS, answer, message, render_block, schema,
                                          targets, verify)
from v2_pipeline.five_label.pool import highlightable


def source(idx, quote="The results are final.", page=4):
    return {"id": idx, "quote": quote, "page": page, "highlights": {str(page): [[1, 1, 4, 4]]}}


def para(*spans):
    return {"doc": "not a clue", "section": "conditions", "whole": True, "spans": list(spans)}


def packet_fixture(question="能这样做吗？", extra=True):
    rounds = [[para(source(2), source(0, "ambiguous location"))]]
    if extra:
        rounds.append([para(source(8, "This procedure is disallowed."))])
    return {"question": question, "targets": targets(question), "rounds": rounds}


def result(label, *ids):
    return {"label": label, "proof": list(ids)}


class TargetTests(TestCase):
    def test_bilingual(self):
        self.assertEqual(list(targets("A 怎么设置，B 如何恢复？").values()), ["A 怎么设置，", "B 如何恢复？"])
        self.assertEqual(len(targets("How is it set, and where is it stored?")), 2)

    def test_conserve_condition(self):
        query = "我手里的是3.5版，界面上找不到选项。怎么做？还有其他限制吗？"
        self.assertEqual(targets(query), {"Q1": query.split("还有")[0], "Q2": "还有其他限制吗？"})

    def test_never_uses_headings(self):
        req = packet_fixture("补充说明。我需要去哪里申请？")
        self.assertEqual(req["targets"], {"Q1": req["question"]})
        self.assertNotIn("conditions", str(req["targets"]))

    def test_no_file_metadata(self):
        p = packet_fixture()
        text = message(p["question"], p["targets"], map(render_block, p["rounds"][0]))
        self.assertNotIn("not a clue", text)
        self.assertIn("[-] ambiguous location", text)
        self.assertIn("[2] The results are final.", text)

    def test_bounds(self):
        for q in (" ", "a" * 513):
            with self.assertRaises(ValueError):
                targets(q)
        long = "哪一个？" * 10
        self.assertEqual("".join(targets(long).values()), long)

    def test_closed_schema(self):
        spec = schema({"Q1": "why"}, [9, 7])
        entry = spec["properties"]["Q1"]
        self.assertEqual(set(entry["required"]), {"label", "proof"})
        self.assertEqual(tuple(entry["properties"]["label"]["enum"]), LABELS)
        self.assertEqual(entry["properties"]["proof"]["items"]["enum"], [7, 9])
        self.assertFalse(entry["additionalProperties"])


class ReaderTests(TestCase):
    def run_case(self, packet, *responses):
        self.calls = []
        def infer(text, spec):
            self.calls.append((text, spec))
            return responses[len(self.calls) - 1]
        return answer(packet, infer, highlightable)

    def test_negative_is_answer(self):
        c = self.run_case(packet_fixture(), {"Q1": result("REFUTE", 2)})
        self.assertEqual(c["status"], "COMPLETE")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(c["items"][0]["citations"], [source(2)])
        self.assertNotIn("summary", c)

    def test_model_cannot_rewrite_quotes(self):
        c = self.run_case(packet_fixture(extra=False), {"Q1": {**result("SUPPORT", 2), "quote": "new"}})
        self.assertEqual(c["status"], "PARTIAL")
        self.assertNotIn("new", str(c))

    def test_wrong_types_not_ids(self):
        for val in (True, 2.0, "2", None, -1, 0, 8, {}):
            c = self.run_case(packet_fixture(extra=False), {"Q1": result("SUPPORT", val)})
            self.assertEqual(c["status"], "PARTIAL")
            self.assertFalse(c["items"][0]["verified"])

    def test_missing_proof_is_not_complete(self):
        for label in ("SUPPORT", "REFUTE"):
            r = self.run_case(packet_fixture(extra=False), {"Q1": result(label)})
            self.assertEqual(r["items"][0]["label"], "NO_RULE")

    def test_duplicate_numbers(self):
        c = self.run_case(packet_fixture(), {"Q1": result("SUPPORT", 2, 2)})
        self.assertEqual(len(c["items"][0]["citations"]), 1)

    def test_wrong_page_is_rejected(self):
        p = packet_fixture(extra=False)
        p["rounds"][0][0]["spans"][0]["page"] = 5
        c = self.run_case(p, {"Q1": result("SUPPORT", 2)})
        self.assertEqual(c["status"], "PARTIAL")

    def test_unknown_condition_needs_user(self):
        c = self.run_case(packet_fixture(), {"Q1": result("NEED_FACT", 2)})
        self.assertEqual(c["status"], "NEED_CLARIFY")
        self.assertEqual(len(self.calls), 1)

    def test_partial_to_complete(self):
        c = self.run_case(packet_fixture("能做吗？如何做？"), {"Q1": result("SUPPORT", 2)},
                          {"Q1": result("REFUTE", 8), "Q2": result("SUPPORT", 8)})
        self.assertEqual(c["status"], "COMPLETE")
        self.assertEqual([i["citations"][0]["id"] for i in c["items"]], [2, 8])
        self.assertEqual(c["items"][0]["label"], "SUPPORT")
        self.assertEqual(len(self.calls), 2)

    def test_never_inherit_authority(self):
        c = self.run_case(packet_fixture(), {"Q1": result("NO_RULE", 2)}, {"Q1": result("SUPPORT", 2)})
        self.assertEqual(c["status"], "PARTIAL")
        self.assertEqual(c["items"][0]["citations"], [source(2)])

    def test_unanswered_aspect_stays_open(self):
        r = self.run_case(packet_fixture("问一？问二？", False), {"Q1": result("SUPPORT", 2)})
        self.assertEqual(r["status"], "PARTIAL")
        self.assertEqual(r["items"][1]["label"], "NO_RULE")

    def test_irrelevant_is_distinct(self):
        r = self.run_case(packet_fixture(), {"Q1": result("IRRELEVANT")}, {"Q1": result("IRRELEVANT")})
        self.assertEqual(r["status"], "NO_SUPPORT")
        self.assertEqual(len(self.calls), 2)
        invalid = verify({"Q1": result("IRRELEVANT", 2)}, ["Q1"], {2: source(2)}, highlightable)
        self.assertFalse(invalid["Q1"]["verified"])

    def test_no_evidence_no_calls(self):
        p = packet_fixture(extra=False)
        p["rounds"][0] = []
        self.assertNotEqual(self.run_case(p)["status"], "COMPLETE")
        self.assertFalse(self.calls)

    def test_duplicates_not_lookup(self):
        p = packet_fixture()
        p["rounds"][1] = p["rounds"][0]
        self.run_case(p, {"Q1": result("NO_RULE")})
        self.assertEqual(len(self.calls), 1)

    def test_attacker_cannot_swap_source(self):
        p = packet_fixture()
        p["rounds"][1].append(para(source(2, "forged")))
        with self.assertRaises(ValueError):
            self.run_case(p, {"Q1": result("NO_RULE")})

    def test_reject_third_window(self):
        p = packet_fixture()
        p["rounds"].append([para(source(5))])
        with self.assertRaises(ValueError):
            self.run_case(p)

    def test_reject_target_drift(self):
        p = packet_fixture()
        p["targets"]["Q1"] = "new"
        with self.assertRaises(ValueError):
            self.run_case(p)
