"""语料、链配置与冻结/评分装置的本地可复现检查（标准库 unittest）。"""

import json
import tempfile
import unittest
from pathlib import Path

from v2_pipeline.eval.chain_planner import (
    bm25_pseudo_screen,
    bridge_word_violations,
    load_chain_config,
    validate_chain_config,
)
from v2_pipeline.eval.contract import BM25, sha256_file
from v2_pipeline.eval.corpus_source import (
    EXPECTED_ARTICLE_COUNT,
    build_clause_links,
    load_relations,
    load_verified_corpus,
    split_manifest,
)
from v2_pipeline.eval.freeze_eval import FreezeMismatch, freeze_eval_set, verify_frozen_manifest
from v2_pipeline.eval.scoring import aggregate, evaluate_question

CORPUS_ERROR = None
try:
    BUNDLE = load_verified_corpus()
except Exception as exc:  # asset absent in a clean clone
    BUNDLE = None
    CORPUS_ERROR = str(exc)


class CorpusContractTest(unittest.TestCase):
    def setUp(self):
        if BUNDLE is None:
            self.skipTest("local corpus asset unavailable: %s" % CORPUS_ERROR)

    def test_corpus_counts_and_split_isolation(self):
        self.assertEqual(BUNDLE.meta["article_count"], EXPECTED_ARTICLE_COUNT)
        self.assertTrue(BUNDLE.meta["rowid_continuous"])
        self.assertEqual(
            BUNDLE.meta["per_document"],
            {"rail_quality": 75, "construction_quality": 82},
        )
        splits = split_manifest(BUNDLE)
        self.assertEqual(
            splits["eval_article_count"] + splits["pool_article_count"],
            EXPECTED_ARTICLE_COUNT,
        )
        self.assertFalse(set(splits["eval_article_ids"]) & set(splits["pool_article_ids"]))
        for chapter in splits["chapters"]:
            self.assertIn(chapter["split"], ("eval", "pool"))

    def test_chain_config_valid_and_bridge_free(self):
        links, _ = build_clause_links(BUNDLE, load_relations())
        config = load_chain_config()
        validated = validate_chain_config(config, BUNDLE, links)
        categories = {item["chain"]["category"] for item in validated["chains"]}
        self.assertEqual(
            categories, {"single", "implicit_multihop", "broken_chain", "no_answer"}
        )
        for item in validated["chains"]:
            self.assertEqual(bridge_word_violations(item["template_question"]), [])
            for article_id in item["chain"]["required_ids"]:
                self.assertEqual(BUNDLE.split_of(article_id), "eval")


class PseudoScreenTest(unittest.TestCase):
    def test_bm25_top3_pseudo_rule(self):
        docs = [
            {"article_id": "a:1", "text": "试块现场取样送检"},
            {"article_id": "b:2", "text": "试块取样必须监督"},
            {"article_id": "c:3", "text": "无关内容"},
            {"article_id": "d:4", "text": "竣工验收备案"},
            {"article_id": "e:5", "text": "质量事故报告"},
        ]
        bm25 = BM25(docs)
        self.assertTrue(bm25_pseudo_screen("试块取样", ["a:1", "b:2"], bm25, top_n=3)["pseudo_multihop"])
        self.assertFalse(bm25_pseudo_screen("试块取样", ["a:1", "c:3"], bm25, top_n=2)["pseudo_multihop"])


def _fake_corpus_fingerprint(base: Path):
    corpus = base / "corpus"
    corpus.mkdir(parents=True, exist_ok=True)
    names = ("clauses.jsonl", "links.jsonl", "split_manifest.json", "external_refs.json")
    for name in names:
        (corpus / name).write_text("{}\n", encoding="utf-8")
    fingerprint = {
        "corpus": {
            "corpus_sha256": "deadbeef",
            "source_file_sha256": "cafebabe",
            "article_count": 157,
        },
        "artifact_sha256": {name: sha256_file(corpus / name) for name in names},
    }
    (corpus / "corpus_fingerprint.json").write_text(
        json.dumps(fingerprint), encoding="utf-8"
    )


def _fake_questions(base: Path):
    rows = [
        {"qid": "S-01", "category": "single", "split": "eval", "question": "夹具单条题甲"},
        {"qid": "MH-01", "category": "implicit_multihop", "split": "eval", "question": "夹具多跳题乙"},
        {"qid": "BR-01", "category": "broken_chain", "split": "eval", "question": "夹具断链题丙"},
        {"qid": "NA-01", "category": "no_answer", "split": "eval", "question": "夹具无答案题丁"},
    ]
    path = base / "questions" / "eval_questions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    return path


class FreezeTest(unittest.TestCase):
    def test_freeze_then_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            _fake_corpus_fingerprint(base)
            questions_path = _fake_questions(base)
            manifest_path = base / "frozen.json"
            manifest = freeze_eval_set(base, manifest_path, {"top_k": 10})
            self.assertEqual(manifest["questions"]["count"], 4)
            self.assertEqual(verify_frozen_manifest(manifest_path)["questions"]["count"], 4)
            questions_path.write_text(
                questions_path.read_text(encoding="utf-8") + "\n", encoding="utf-8"
            )
            with self.assertRaises(FreezeMismatch):
                verify_frozen_manifest(manifest_path)


def _valid_item(article_id, source_id, doc_id="rail_quality", version="amended_2021_12_23"):
    return {
        "source_id": source_id,
        "role_tag": "证据",
        "article_id": article_id,
        "doc_id": doc_id,
        "doc_title": "标题",
        "version_id": version,
        "article_no": "第八条",
        "snippet": "摘录",
        "full_text": "全文",
        "hop": 1,
    }


def _card(mode, items, completeness="COMPLETE", note=None, hops=None):
    for index, item in enumerate(items):
        item["source_id"] = "S%d" % (index + 1)
        if hops:
            item["hop"] = hops[index]
    group = {
        "group_id": "G1",
        "scenario_label": "证据组",
        "completeness": completeness,
        "items": items,
        "summary": {"status": "done", "text": "依据 [S1] 的条款。", "cited_ids": ["S1"]},
    }
    if note is not None:
        group["missing_note"] = note
    return {"mode": mode, "query": "q", "groups": [group] if items else [], "timings_ms": {}}


class ScoringFixtureTest(unittest.TestCase):
    def test_scoring_metrics_on_controlled_fixture(self):
        allowed = {"A", "B", "C", "X", "P"}
        row_single = {
            "qid": "S-01",
            "category": "single",
            "question": "q",
            "required_ids": ["A"],
            "pollution_ids": ["C"],
            "allowed_doc_ids": ["rail_quality"],
        }
        good = evaluate_question(row_single, _card("single", [_valid_item("A", "S1")]), "p", allowed)
        self.assertTrue(good["chain_complete"])
        self.assertFalse(good["polluted"])

        polluted = evaluate_question(
            row_single,
            _card("group", [_valid_item("A", "S1"), _valid_item("C", "S2")]),
            "p",
            allowed,
        )
        self.assertTrue(polluted["polluted"])
        self.assertEqual(polluted["pollution_hits"], ["C"])

        row_mh = {
            "qid": "MH-01",
            "category": "implicit_multihop",
            "question": "q",
            "required_ids": ["A", "B"],
            "pollution_ids": ["C"],
            "allowed_doc_ids": ["rail_quality"],
            "_hop1_top10": ["A", "X"],
        }
        hop2 = evaluate_question(
            row_mh,
            _card("group", [_valid_item("A", "S1"), _valid_item("B", "S2")], hops=[1, 2]),
            "p",
            allowed,
        )
        self.assertTrue(hop2["hop2_gain"])
        self.assertEqual(hop2["hop2_net_gain"], 1)

        row_broken = {
            "qid": "BR-01",
            "category": "broken_chain",
            "question": "q",
            "required_ids": ["A"],
            "pollution_ids": [],
            "allowed_doc_ids": ["rail_quality"],
        }
        honest = evaluate_question(
            row_broken,
            _card("group", [_valid_item("A", "S1")], "PARTIAL", note="外部条例未入库"),
            "p",
            allowed,
        )
        self.assertTrue(honest["missing_evidence_honest"])

        row_na = {
            "qid": "NA-01",
            "category": "no_answer",
            "question": "q",
            "required_ids": [],
            "pollution_ids": [],
            "allowed_doc_ids": [],
        }
        no_answer = evaluate_question(row_na, _card("no_support", []), "p", allowed)
        self.assertTrue(no_answer["no_answer_honest"])

        metrics = aggregate([good, polluted, hop2, honest, no_answer])
        self.assertEqual(
            metrics["first_group_chain_completeness"]["scope_all_answerable"]["numerator"], 3
        )
        self.assertAlmostEqual(
            metrics["first_group_pollution_rate"]["scope_all_questions"]["value"], 0.2
        )
        self.assertEqual(metrics["hop2_out_of_pool_net_gain"]["net_gain_count"], 1)
        self.assertEqual(metrics["missing_evidence_honesty_rate"]["value"], 1.0)
        self.assertEqual(metrics["no_answer_honesty_rate"]["value"], 1.0)

    def test_pool_opportunity_depends_on_first_hop_coverage(self):
        base = {
            "qid": "MH-coverage",
            "category": "implicit_multihop",
            "question": "q",
            "required_ids": ["A", "B"],
        }
        no_second_hop = evaluate_question(
            dict(base, _hop1_top10=["A"]),
            _card("single", [_valid_item("A", "S1")]),
            "p",
            {"A", "B", "X"},
        )
        irrelevant_outside_hop = evaluate_question(
            dict(base, _hop1_top10=["A", "B"]),
            _card("group", [_valid_item("A", "S1"), _valid_item("X", "S2")], hops=[1, 2]),
            "p",
            {"A", "B", "X"},
        )
        metric = aggregate([no_second_hop, irrelevant_outside_hop])["hop2_out_of_pool_net_gain"]
        self.assertEqual(metric["outside_required_total"], 1)
        self.assertEqual(metric["gained_questions"], 0)


class NoGoldLeakTest(unittest.TestCase):
    def test_pipelines_source_does_not_reference_gold_fields(self):
        source = (Path(__file__).resolve().parents[1] / "pipelines.py").read_text(encoding="utf-8")
        self.assertNotIn("required_ids", source)
        self.assertNotIn("pollution_ids", source)
        self.assertNotIn("category", source)


if __name__ == "__main__":
    unittest.main()