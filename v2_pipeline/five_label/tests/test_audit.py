from pathlib import Path
import tempfile
from unittest import TestCase

import pymupdf

from v2_pipeline.five_label.benchmark import unique_fields
from v2_pipeline.five_label.budget import MODELS, Budget, bank, output_budget, window
from v2_pipeline.five_label.core import answer, targets
from v2_pipeline.five_label.pilot import (compile_example, fingerprint, local_context,
                                          numbered, read_cases)
from v2_pipeline.five_label.pilot_export import distribution, pairing, review_note, verify_row
from v2_pipeline.five_label.pilot_index import pages_and_records
from v2_pipeline.five_label.pool import (canonical, digest, highlightable, located,
                                        make_blocks, save, sentences)
from v2_pipeline.five_label.score import replay, summarize


def example(n, text):
    return {"id": n, "quote": text, "sid": "1." + str(n), "highlights": {"1": [[1, 2, 4, 5]]},
            "page": 1, "sha256": "fixture"}


def section(n, text):
    return {"section": "reference", "whole": True, "spans": [example(n, text)]}


def sample():
    return {"key": "x", "question": "怎么核对？", "targets": targets("怎么核对？"),
            "blocks": [section(1, "a" * 90), section(2, "b" * 90), section(3, "c" * 90)]}


class Costs(Budget):
    def __init__(self):
        pass

    def counts(self, text):
        return {k: len(text) + (25 if k == "9b" else 0) for k in MODELS}


class BudgetTests(TestCase):
    def test_no_truncation_for_any_tier(self):
        row = sample()
        ctx = 340
        plan = Costs().pack(row, ctx)
        self.assertEqual(plan["indices"], [[0], [1]])
        for lengths in plan["counts"]:
            self.assertTrue(all(n + 24 + output_budget(row["targets"]) <= ctx for n in lengths.values()))
        self.assertEqual(window(row, plan)["rounds"][0], [row["blocks"][0]])

    def test_no_room(self):
        plan = Costs().pack(sample(), 112)
        self.assertEqual(plan["indices"], [[]])

    def test_no_supplement_when_all_fit(self):
        plan = Costs().pack(sample(), 2048)
        self.assertEqual(plan["indices"], [[0, 1, 2]])

    def test_no_oracle_inputs(self):
        row = sample()
        plan = Costs().pack(row, 340)
        changed = {**row, "correct_answer": 3, "truth": "SUPPORT"}
        self.assertEqual(window(changed, plan), window(row, plan))
        self.assertNotIn("truth", canonical(window(changed, plan)))

    def test_no_location_no_authority(self):
        row = sample()
        row["blocks"][0]["spans"][0]["id"] = 0
        self.assertEqual(Costs().pack(row, 340)["indices"], [[1], [2]])

    def test_rejects_record_order_drift(self):
        with self.assertRaises(ValueError):
            window({"key": "other"}, Costs().pack(sample(), 340))

    def test_no_duplicate_output_fields(self):
        with self.assertRaises(ValueError):
            unique_fields([("proof", [1]), ("proof", [2])])

    def test_tampered_bank_fails_before_scoring(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            file = path / "candidates.jsonl"
            file.write_text(canonical(sample()), encoding="utf8")
            save(path / "bank.json", {"questions": 1, "candidates_sha256": digest(file)})
            self.assertEqual(bank(path), [sample()])
            with self.assertRaises(FileExistsError):
                save(path / "bank.json", {})
            file.write_text("{}", encoding="utf8")
            with self.assertRaises(ValueError):
                bank(path)

    def test_replay_detects_tampering(self):
        row = sample()
        plan = Costs().pack(row, 340)
        packet = window(row, plan)
        plan["question_and_evidence_sha256"] = fingerprint(packet)
        calls = []
        def infer(b, s):
            reply = {"Q1": {"label": "REFUTE", "proof": [1]}}
            calls.append({"hop": 1, "response": canonical(reply), "reason": "stop",
                          "input_sha256": fingerprint([b, s]), "estimated_tokens": len(b),
                          "prompt_tokens": len(b), "output_tokens": 10})
            return reply
        card = answer(packet, infer, highlightable)
        result = {"card": card, "calls": calls}
        self.assertEqual(replay(result, row, plan, "4b"), (packet, card))
        result["card"]["status"] = "PARTIAL"
        with self.assertRaises(ValueError):
            replay(result, row, plan, "4b")
        result["calls"][0]["input_sha256"] = "fake"
        with self.assertRaises(ValueError):
            replay(result, row, plan, "4b")

    def test_metrics_keep_denominators_separate(self):
        r = dict(answerable=True, needed=1, original_pool=1, first_window=1, visible=1,
                 possible=1, cited=1, elapsed_ms=100, calls=1, deleted=False, complete=True,
                 labels=["REFUTE"], strict=True, false_complete=False, invalid=0, quote_count=1,
                 quote_highlighted=1, wrong_document_quotes=0)
        s = summarize([r, dict(r, strict=False, complete=False), dict(r, strict=False, cited=0, false_complete=True),
                       dict(r, strict=False, false_complete=True, deleted=True, answerable=False)])
        self.assertEqual((s["strict"], s["coverage"]["cited"]["all"], s["answerable"]), (1, 2, 3))
        self.assertEqual((s["false_cuts"], s["controls"], s["incomplete_marked_complete"]), (1, 1, 1))


class PilotAndSourceTests(TestCase):
    def test_sentence_number_decimal_table(self):
        text = "第16条在3.5生效。Value is 9.7. Skip this!"
        pieces = [text[a:b].strip() for a, b in sentences(text)]
        self.assertEqual(pieces, ["第16条在3.5生效。", "Value is 9.7.", "Skip this!"])
        self.assertEqual(list(sentences(text, "table")), [(0, len(text))])

    def test_decimal_heading_and_abbreviation(self):
        text = "2.3. Scope applies to e.g. Platforms. More follows."
        self.assertEqual([text[a:b].strip() for a, b in sentences(text)],
                         ["2.3. Scope applies to e.g. Platforms.", "More follows."])

    def test_decimal_at_sentence_end(self):
        text = "Version 1.0.\nNext sentence."
        self.assertEqual([text[a:b].strip() for a, b in sentences(text)],
                         ["Version 1.0.", "Next sentence."])

    def test_actual_pdf_and_forgery(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            text = "A complete example sentence."
            page.insert_text((92, 120), text)
            row = dict(page=1, pages=[1], text=text, article_id="a", doc_key="b",
                       source_sha256="sha", kind="passage")
            ref = located(pdf, row, 0, len(text))
            self.assertTrue(highlightable(ref))
            self.assertEqual(ref["quote"], text)
            self.assertEqual(pages_and_records(pdf, "en")[1][0]["quote"], text)
            req = {"doc": "abc", "section": "a", "whole": True, "original": [{"P1.1": "forged"}]}
            with self.assertRaises(ValueError):
                make_blocks([req], {"P1": row}, {"a": row}, pdf, {})

    def test_ambiguous_pdf_excluded(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            for n in (80, 138):
                page.insert_text((50, n), "A sentence that repeats.")
            self.assertFalse(pages_and_records(pdf, "en")[1])

    def test_enumeration_with_page_break(self):
        rows = [{"page": pg, "quote": q} for pg, q in [
            (1, "规则如下："), (1, "（一）甲；"), (1, "（二）乙"), (2, "的说明；"), (2, "（三）丙。")]]
        self.assertEqual(list(local_context(rows, 0, "zh")), list(range(5)))
        self.assertIn(0, local_context(rows, 4, "zh"))

    def test_no_gold_insertion(self):
        q = "如何处理？"
        job = {"case": "demo", "pair": "p", "kind": "support", "book": "a", "query": q,
               "judgments": [{"label": "SUPPORT", "anchors": ["1.9"]}]}
        blocks = [section(n, str(n)) for n in range(1, 6)]
        body, numbered_blocks = numbered(blocks, q, targets(q))
        row, error = compile_example(job, {}, numbered_blocks, body, {}, [])
        self.assertIsNone(row)
        self.assertEqual(error["missing"], ["1.9"])

    def test_train_inference_same_format(self):
        q = "怎么办？可以做吗？"
        job = {"case": "demo", "pair": "p", "kind": "missing_part", "book": "a", "query": q,
               "judgments": [{"label": "SUPPORT", "anchors": ["1.1"]},
                             {"label": "NO_RULE", "anchors": ["1.2"]}]}
        body, blocks = numbered([section(n, str(n)) for n in range(1, 6)], q, targets(q))
        row, error = compile_example(job, {"lang": "en", "sha256": "s"}, blocks, body, {}, [])
        self.assertIsNone(error)
        self.assertEqual(row["card_status"], "PARTIAL")
        self.assertEqual([v["role"] for v in row["messages"]], ["system", "user", "assistant"])
        self.assertNotIn("missing_part", row["messages"][1]["content"])
        self.assertNotIn("demo", row["messages"][1]["content"])

    def test_missing_subquestion_in_pilot_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            job = {"case": "test", "query": "怎么做？多少人？",
                   "judgments": [{"label": "NO_RULE", "anchors": ["3.4"]}]}
            save(path / "pairs-one.json", [job])
            with self.assertRaises(ValueError):
                read_cases(path)


class PilotDeliveryTests(TestCase):
    def row(self, label="SUPPORT", cut=False):
        q = "在哪里查询？"
        src = {"sha256": "cut" if cut else "fixture", "lang": "zh"}
        job = {"case": "gap" if cut else "source", "pair": "p",
               "kind": "referenced_gap" if cut else "referenced_intact",
               "query": q, "book": "test",
               "judgments": [{"label": label, "anchors": ["1.1"] if cut else ["1.1", "1.2"]}]}
        blocks = []
        for n in range(1, 7):
            if n == 2 and cut:
                continue
            b = section(n, str(n))
            span = b["spans"][0]
            span.pop("id")
            span["sha256"] = src["sha256"]
            b.update(hit=span["sid"], rank=n)
            blocks.append(b)
        body, selected = numbered(blocks, q, targets(q))
        ranked = [{"sid": b["hit"], "rank": b["rank"]} for b in blocks]
        row, error = compile_example(job, src, selected, body, {"demo": 50}, ranked)
        self.assertIsNone(error)
        return row

    def test_round_trip_and_observable_counterfactual(self):
        a, b = self.row(), self.row("NO_RULE", cut=True)
        props = {"p": {"query": a["query"], "anchor": "1.1", "refs": ["1.2"]}}
        self.assertEqual(pairing([a, b], props), {"physical_deletion": 1})
        self.assertEqual(distribution([a, b])["labels"], {"SUPPORT": 1, "NO_RULE": 1})
        self.assertEqual(verify_row(b)["status"], "PARTIAL")
        props["p"]["anchor"] = "1.2"
        with self.assertRaises(ValueError):
            pairing([a, b], props)

    def test_modified_chat_rejected_even_with_rehashed_job(self):
        row = self.row()
        row["messages"][1]["content"] += " correct answer"
        row["result_sha256"] = fingerprint(row["messages"])
        with self.assertRaises(ValueError):
            verify_row(row)

    def test_no_missing_fact_without_an_observable_condition(self):
        row = self.row("NEED_FACT")
        with self.assertRaises(ValueError):
            review_note(row, {}, {})
        self.assertIn("型号", review_note(row, {"missing_facts": {"source": "设备型号"}}, {}))

    def test_unrelated_requires_counterpart_in_different_document(self):
        pos = {**self.row(), "kind": "support"}
        neg = {**self.row("REFUTE"), "case": "opposite", "query": "反问", "kind": "refute"}
        irrelevant = {**self.row(), "case": "unknown", "kind": "unrelated"}
        with self.assertRaises(ValueError):
            pairing([pos, neg, irrelevant], {})
        irrelevant["source"] = "unrelated manual"
        self.assertEqual(pairing([pos, neg, irrelevant], {})["different_manual"], 1)

    def test_unretrieved_or_cross_document_evidence_rejected(self):
        for field in ("rank", "sha256", "highlights"):
            with self.subTest(field=field):
                row = self.row()
                if field == "rank":
                    row["ranked"].clear()
                else:
                    row["blocks"][0]["spans"][0][field] = {} if field == "highlights" else "other"
                with self.assertRaises(ValueError):
                    verify_row(row)
