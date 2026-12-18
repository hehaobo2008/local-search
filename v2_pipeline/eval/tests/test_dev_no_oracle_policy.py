"""DEV 无 oracle 策略的离线单测（标准库 unittest，不访问模型/网络）。"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2_pipeline.eval import run_dev_no_oracle_hop as runner_module  # noqa: E402
from v2_pipeline.eval.dev_no_oracle_policy import (  # noqa: E402
    build_bridge_terms,
    candidate_is_supported,
    collect_hop_candidates,
    completeness_from_gaps,
    detect_external_reference,
    gap_report,
    out_of_scope_term,
    rank_hop_candidates,
)


def _clause(article_id, doc_id, article_no, text, chapter="ch01", version_id=None, scope_tag=None):
    return {
        "article_id": article_id,
        "doc_id": doc_id,
        "doc_title": "测试文档",
        "version_id": version_id or "%s:v1" % doc_id,
        "scope_tag": scope_tag or "%s:v1" % doc_id,
        "article_no": article_no,
        "chapter": chapter,
        "text": text,
        "pdf_page_start": -1,
        "source_url": "",
    }


class FakeBundle:
    def __init__(self, clauses, eval_docs=(), links=()):
        self.clauses = list(clauses)
        self.by_id = {clause["article_id"]: clause for clause in clauses}
        self.links = list(links)
        self.split = {
            clause["article_id"]: ("eval" if clause["doc_id"] in eval_docs else "pool")
            for clause in clauses
        }

    def clause(self, article_id):
        return self.by_id[article_id]

    def split_of(self, article_id):
        return self.split[article_id]


class FakeRetriever:
    def __init__(self, rows):
        self.rows = rows
        self.bundle = FakeBundle([row for _, row in rows])

    def ranking_bm25(self, query, top_k=30):
        return [
            {"article_id": row["article_id"], "rank": rank, "score": float(100 - rank)}
            for rank, (_, row) in enumerate(self.rows, start=1)
        ][:top_k]


IDF = {
    "罚款": 5.0,
    "处罚": 4.5,
    "责令": 4.0,
    "阶段": 4.0,
    "光缆": 3.0,
    "钻探": 3.0,
    "码头": 3.5,
    "报废": 3.0,
    "铁路": 1.0,
    "路道": 1.5,
    "道口": 1.5,
    "发生": 1.2,
    "生故": 2.5,
    "故障": 2.5,
    "装载": 2.2,
    "载物": 2.2,
    "看守": 2.5,
    "人员": 1.0,
    "安全": 1.0,
    "地点": 1.8,
    "立即": 1.5,
}

DUMP_CLAUSE = _clause(
    "rail_08_art048",
    "rail_08",
    "第四十八条",
    "机动车在铁路道口内发生故障的，应当立即移至安全地点并报告看守人员。",
    chapter="rail_08_ch04",
    scope_tag="铁路道口故障处置",
)
PENALTY_CLAUSE = _clause(
    "rail_08_art094",
    "rail_08",
    "第九十四条",
    "违反本条例第四十八条规定的，由铁路监督管理机构责令改正，处1000元以上5000元以下的罚款。",
    chapter="rail_08_ch07",
    scope_tag="铁路道口故障处置",
)
WRONG_DOC_PENALTY = _clause(
    "rail_20_art068",
    "rail_20",
    "第六十八条",
    "擅自在铁路线路上铺设平交道口的，由公安机关责令限期拆除，可以并处罚款。",
    chapter="rail_20_ch04",
    scope_tag="铁路道口故障处置",
)

QUESTION_SINGLE = (
    "机动车在铁路道口内发生故障、装载物掉下来，现场来不及挪到安全地点又没有拦停列车、报告的，会有什么后果？"
)


class GapDetectionTest(unittest.TestCase):
    def test_single_sentence_gap_detected_without_second_question_mark(self):
        self.assertEqual(QUESTION_SINGLE.count("？"), 1)
        gaps = gap_report(QUESTION_SINGLE, [DUMP_CLAUSE], IDF)
        self.assertEqual([gap["aspect"] for gap in gaps], ["consequence"])
        self.assertIn("罚款", gaps[0]["missing_anchors"])

    def test_gap_closed_once_penalty_anchor_present(self):
        self.assertEqual(gap_report(QUESTION_SINGLE, [DUMP_CLAUSE, PENALTY_CLAUSE], IDF), [])

    def test_one_clause_is_not_complete(self):
        completeness, note, remaining = completeness_from_gaps(QUESTION_SINGLE, [DUMP_CLAUSE], IDF)
        self.assertEqual(completeness, "PARTIAL")
        self.assertIn("consequence", note)
        self.assertTrue(remaining)
        completeness, note, remaining = completeness_from_gaps(
            QUESTION_SINGLE, [DUMP_CLAUSE, PENALTY_CLAUSE], IDF
        )
        self.assertEqual(completeness, "COMPLETE")
        self.assertEqual(note, "")
        self.assertEqual(remaining, [])

    def test_question_without_asked_aspect_has_no_gap(self):
        self.assertEqual(gap_report("铁路建设工程设计一般在什么时候开展？", [DUMP_CLAUSE], IDF), [])


class BridgeTermTest(unittest.TestCase):
    def test_bridge_terms_use_edge_and_seed_evidence(self):
        gaps = gap_report(QUESTION_SINGLE, [DUMP_CLAUSE], IDF)
        links = [
            {"from_id": "rail_08_art048", "to_id": "rail_08_art094",
             "link_type": "term_bridge", "bridge_term": "铁路道口安全管理"}
        ]
        terms, sources = build_bridge_terms(
            QUESTION_SINGLE, [DUMP_CLAUSE], links, gaps, IDF,
        )
        self.assertIn("铁路道口安全管理", terms)
        self.assertEqual(sources["铁路道口安全管理"], "term_bridge")
        self.assertIn("罚款", terms)
        self.assertEqual(sources["罚款"], "gap_anchor")
        self.assertIn("看守", terms)
        self.assertEqual(sources["看守"], "seed_salient")

    def test_model_bridge_query_is_accepted_as_model_output(self):
        gaps = gap_report(QUESTION_SINGLE, [DUMP_CLAUSE], IDF)
        terms, sources = build_bridge_terms(
            QUESTION_SINGLE, [DUMP_CLAUSE], [], gaps, IDF, model_bridge_query="铁路道口 罚款",
        )
        self.assertIn("铁路道口", terms)
        self.assertEqual(sources["铁路道口"], "model_bridge_query")
        self.assertIn("罚款", terms)


class ScopeLockTest(unittest.TestCase):
    def test_locked_retrieval_excludes_cross_doc_candidate(self):
        retriever = FakeRetriever([
            (1, PENALTY_CLAUSE),
            (2, WRONG_DOC_PENALTY),
        ])
        locked = collect_hop_candidates(
            retriever, "罚款 处罚", [DUMP_CLAUSE], set(), scope_locked=True
        )
        self.assertEqual([row["article_id"] for row in locked], ["rail_08_art094"])
        unlocked = collect_hop_candidates(
            retriever, "罚款 处罚", [DUMP_CLAUSE], set(), scope_locked=False
        )
        self.assertEqual(
            [row["article_id"] for row in unlocked],
            ["rail_08_art094", "rail_20_art068"],
        )

    def test_locked_retrieval_excludes_other_version_of_same_doc(self):
        other_version = _clause(
            "rail_08_art094",
            "rail_08",
            "第九十四条",
            "旧版本罚款条款。",
            chapter="rail_08_ch07",
            version_id="rail_08:old",
            scope_tag="铁路道口故障处置",
        )
        retriever = FakeRetriever([(1, other_version)])
        locked = collect_hop_candidates(
            retriever, "罚款", [DUMP_CLAUSE], set(), scope_locked=True
        )
        self.assertEqual(locked, [])

    def test_equal_unknown_scope_does_not_authorize_second_hop(self):
        for tag in (None, "", "同版适用范围", "rail_08:rail_08:v1"):
            with self.subTest(tag=tag):
                seed = dict(DUMP_CLAUSE, scope_tag=tag)
                candidate = dict(PENALTY_CLAUSE, scope_tag=tag)
                retriever = FakeRetriever([(1, candidate)])
                result = collect_hop_candidates(retriever, "罚款", [seed], set(), scope_locked=True)
                self.assertEqual(result, [])

    def test_lock_also_filters_multiple_model_selected_articles(self):
        first = dict(DUMP_CLAUSE, scope_tag="同版适用范围")
        second = dict(PENALTY_CLAUSE, scope_tag="同版适用范围")
        retriever = FakeRetriever([(1, first), (2, second)])
        runner = Mock(retriever=retriever, links=[])
        runner._hop1.return_value = ([first, second], {})
        runner._group_rank.return_value = [first, second]
        ids = [first["article_id"], second["article_id"]]
        result = runner_module._predict_evidence(
            QUESTION_SINGLE, {"status": "COMPLETE", "selected_ids": ids},
            runner, retriever.bundle, IDF, {}, ids, scope_locked=True,
        )
        self.assertEqual(result["diagnostics"]["scope_filtered_model_ids"], [ids[1]])
        self.assertEqual(result["diagnostics"]["in_pool_added"], [])
        self.assertEqual(result["diagnostics"]["bridge_added"], [])
        self.assertEqual(result["result"]["groups"][0]["completeness"], "PARTIAL")
        self.assertEqual([row["article_id"] for row in result["result"]["groups"][0]["items"]], ids[:1])


class CandidateRankingTest(unittest.TestCase):
    def test_citation_of_seed_article_wins_tie(self):
        gaps = gap_report(QUESTION_SINGLE, [DUMP_CLAUSE], IDF)
        candidates = [
            dict(WRONG_DOC_PENALTY, rank=1),
            dict(PENALTY_CLAUSE, rank=4),
        ]
        ranked = rank_hop_candidates(candidates, [DUMP_CLAUSE], gaps)
        self.assertEqual(ranked[0]["article_id"], "rail_08_art094")
        self.assertTrue(ranked[0]["cited_seed_article"])
        self.assertTrue(ranked[0]["anchor_hit"])

    def test_anchor_only_clause_is_not_accepted_as_support(self):
        self.assertFalse(
            candidate_is_supported(
                {"anchor_hit": True, "cited_seed_article": False, "segment_coverage": 0.0}
            )
        )
        self.assertTrue(
            candidate_is_supported(
                {"anchor_hit": True, "cited_seed_article": True, "segment_coverage": 0.0}
            )
        )
        self.assertTrue(
            candidate_is_supported(
                {"anchor_hit": True, "cited_seed_article": False, "segment_coverage": 0.5}
            )
        )
        self.assertFalse(
            candidate_is_supported(
                {"anchor_hit": True, "cited_seed_article": False, "segment_coverage": 0.49}
            )
        )

    def test_segment_coverage_breaks_tie_without_citation(self):
        question = "初步设计审批后才能开展什么？铁路建设工程设计又分哪几个阶段？"
        seed = _clause(
            "rail_13_art011", "rail_13", "第十一条",
            "铁路建设工程设计在勘察成果验收后开展，初步设计审批后开展施工图设计。",
            chapter="rail_13_ch02",
        )
        related = _clause(
            "rail_13_art028", "rail_13", "第二十八条",
            "定测阶段工作结束后，建设单位应当组织对勘察工作成果进行验收。",
            chapter="rail_13_ch06",
        )
        defining = _clause(
            "rail_13_art003", "rail_13", "第三条",
            "铁路建设工程设计主要包括初步设计和施工图设计两个阶段。",
            chapter="rail_13_ch01",
        )
        idf = {"铁路": 0.5, "建设": 1.2, "工程": 0.8, "设计": 1.0, "阶段": 4.0,
               "定测": 3.0, "勘察": 2.0, "验收": 2.0, "成果": 2.0}
        gaps = gap_report(question, [seed], idf)
        self.assertEqual([gap["aspect"] for gap in gaps], ["stage"])
        candidates = [dict(related, rank=5), dict(defining, rank=8)]
        ranked = rank_hop_candidates(candidates, [seed], gaps)
        self.assertEqual(ranked[0]["article_id"], "rail_13_art003")
        self.assertGreater(ranked[0]["segment_coverage"], ranked[1]["segment_coverage"])


class RefusalTest(unittest.TestCase):
    def test_out_of_scope_domain_refused_when_absent_from_candidates(self):
        self.assertEqual(
            out_of_scope_term("公路工程质量监督手续由哪个机构办理？", [DUMP_CLAUSE["text"]]),
            "公路",
        )
        self.assertEqual(
            out_of_scope_term("公路工程质量监督手续由哪个机构办理？", ["公路工程质量监督规定"]),
            None,
        )
        self.assertEqual(out_of_scope_term("水利工程竣工验收由谁主持？", ["铁路工程验收"]), "水利")
        self.assertEqual(out_of_scope_term("铁路工程质量监督由谁负责？", ["铁路工程验收"]), None)

    def test_external_reference_requires_cue_and_citation(self):
        clause = _clause(
            "rail_04_art030", "rail_04", "第三十条",
            "未对从业人员开展培训的，由铁路监管部门依照《中华人民共和国安全生产法》第九十七条规定处理。",
            chapter="rail_04_ch05",
        )
        known = {"铁路设备质量安全监督管理办法", "铁路安全管理条例"}
        detected = detect_external_reference(
            "没给从业人员培训，会按哪部法律处理？", [clause], known_titles=known
        )
        self.assertIsNotNone(detected)
        self.assertEqual(detected["label"], "《中华人民共和国安全生产法》")
        self.assertIsNone(
            detect_external_reference("没给从业人员培训，会怎么处理？", [clause], known_titles=known)
        )
        self.assertIsNone(
            detect_external_reference("会按哪部法律处理？", [DUMP_CLAUSE], known_titles=known)
        )

    def test_in_library_law_citation_is_not_broken_chain(self):
        in_library = _clause(
            "rail_15_art032", "rail_15", "第三十二条",
            "违反《铁路安全管理条例》规定的，依照该条例处理。",
            chapter="rail_15_ch06",
        )
        external = _clause(
            "rail_04_art030", "rail_04", "第三十条",
            "未对从业人员开展培训，或者未如实记录培训情况的，依照《中华人民共和国安全生产法》第九十七条规定处理。",
            chapter="rail_04_ch05",
        )
        known = {"铁路安全管理条例", "铁路设备质量安全监督管理办法"}
        detected = detect_external_reference(
            "没给从业人员培训，会按哪部法律处理？", [in_library, external], known_titles=known
        )
        self.assertEqual(detected["article_id"], "rail_04_art030")
        self.assertEqual(detected["label"], "《中华人民共和国安全生产法》")


class FreezeSeparationTest(unittest.TestCase):
    def test_preparation_still_checks_question_overlap(self):
        with tempfile.TemporaryDirectory() as tmp:
            formal = Path(tmp) / "formal.jsonl"
            question = "Who authorizes this work?"
            runner_module._write_jsonl(formal, [{"qid": "F", "question": question}])
            with patch.object(runner_module, "FORMAL_QUESTION_CANDIDATES", (formal,)):
                with self.assertRaisesRegex(RuntimeError, "overlaps formal frozen question"):
                    runner_module._formal_question_isolation([{"qid": "D", "question": question}])

    def test_runtime_questions_contain_no_gold_fields(self):
        clauses = [DUMP_CLAUSE, PENALTY_CLAUSE]
        bundle = FakeBundle(clauses)
        cases = [
            {
                "qid": "T-1",
                "form": "single_sentence",
                "retrieval_regime": "second_clause_outside_top10",
                "category": "implicit_multihop",
                "question": QUESTION_SINGLE,
                "required_ids": ["rail_08_art048", "rail_08_art094"],
                "pollution_ids": [],
                "allowed_chapters": ["rail_08_ch04", "rail_08_ch07"],
            }
        ]
        gold = runner_module._resolve_gold(cases, bundle)
        chain_audit = runner_module._chain_audit(cases, bundle)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            manifest = runner_module._freeze(
                out,
                cases,
                gold,
                bundle,
                {"identity_sha256": "test-identity", "builder_dir": "test"},
                "qwen2.5:1.5b-instruct",
                {"status": {}, "resolved_name": "qwen2.5:1.5b-instruct", "digest": "d"},
                {"checked": True, "worst_similarity": 0.1},
                chain_audit,
                {"evaluated_count": 0, "qualified_count": 0, "candidates": [], "definition": {}},
            )
            runtime_rows = [
                json.loads(line)
                for line in (out / "runtime_questions.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(set(runtime_rows[0]), {"qid", "question"})
            self.assertNotIn("required_ids", runtime_rows[0])
            gold_rows = [
                json.loads(line)
                for line in (out / "gold.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(gold_rows[0]["required_ids"], ["rail_08_art048", "rail_08_art094"])
            self.assertEqual(gold_rows[0]["allowed_version_ids"], ["rail_08:v1"])
            self.assertEqual(manifest["runtime_questions"]["fields"], ["qid", "question"])
            self.assertTrue(manifest["gold"]["loaded_only_after_predictions"])
            self.assertEqual(len(manifest["freeze_sha256"]), 64)

            runner_module._verify_recorded_freeze(manifest, "test-identity", "qwen2.5:1.5b-instruct", {"digest": "d"})
            prediction = runner_module._prediction_manifest(manifest)
            self.assertNotIn("gold", prediction)
            self.assertNotIn("chain_audit", prediction)
            self.assertNotIn("implicit_chain_screening", prediction)
            runner_module._verify_recorded_freeze(
                prediction, "test-identity", "qwen2.5:1.5b-instruct", {"digest": "d"},
                prediction_only=True,
            )
            extra_fields = dict(prediction, chain_audit=manifest["chain_audit"])
            extra_fields.pop("prediction_sha256")
            extra_fields["prediction_sha256"] = runner_module.sha256_canonical(extra_fields)
            with self.assertRaisesRegex(RuntimeError, "outside prediction inputs"):
                runner_module._verify_recorded_freeze(
                    extra_fields, "test-identity", "qwen2.5:1.5b-instruct", {"digest": "d"},
                    prediction_only=True,
                )
            with self.assertRaisesRegex(RuntimeError, "decision model identity"):
                runner_module._verify_recorded_freeze(
                    manifest, "test-identity", "qwen2.5:1.5b-instruct", {"digest": "changed"},
                )
            (out / "gold.jsonl").unlink()
            self.assertEqual(runner_module._load_runtime_questions(out, prediction), runtime_rows)
            runtime_path = out / "runtime_questions.jsonl"
            with runtime_path.open("ab") as handle:
                handle.write(b"\n")
            with self.assertRaisesRegex(RuntimeError, "byte hash"):
                runner_module._load_runtime_questions(out, manifest)

    def test_runtime_with_gold_fields_is_rejected_even_if_hashes_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            rows = [{"qid": "Q", "question": "Who approves?", "required_ids": ["target"]}]
            path = out / "runtime_questions.jsonl"
            runner_module._write_jsonl(path, rows)
            manifest = {
                "runtime_questions": {
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "canonical_sha256": runner_module.sha256_canonical(rows),
                    "count": 1,
                }
            }
            with self.assertRaisesRegex(RuntimeError, "question text only"):
                runner_module._load_runtime_questions(out, manifest)

    def test_dev_multihop_chain_kinds_have_zero_implicit(self):
        multihop = [
            case for case in runner_module.DEV_CASES if case["category"] == "implicit_multihop"
        ]
        kinds = [runner_module.CASE_CHAIN_KINDS[case["qid"]] for case in multihop]
        self.assertEqual(kinds.count("implicit_chain"), 0)
        self.assertEqual(kinds.count("explicit_reference_control"), 4)
        self.assertEqual(kinds.count("parallel_question_control"), 1)

    def test_chain_audit_marks_reference_controls(self):
        reference = [
            {
                "from_id": "rail_08_art094",
                "to_id": "rail_08_art048",
                "link_type": "reference",
                "bridge_term": "",
                "df_count": 0,
            }
        ]
        bundle = FakeBundle([DUMP_CLAUSE, PENALTY_CLAUSE], links=reference)
        cases = [
            {
                "qid": "T-MH",
                "form": "single_sentence",
                "category": "implicit_multihop",
                "question": QUESTION_SINGLE,
                "required_ids": ["rail_08_art048", "rail_08_art094"],
            }
        ]
        with patch.dict(runner_module.CASE_CHAIN_KINDS, {"T-MH": "explicit_reference_control"}):
            audit = runner_module._chain_audit(cases, bundle)
        self.assertTrue(audit["T-MH"]["reference_either_direction"])
        self.assertEqual(len(audit["T-MH"]["reference_edges"]), 1)
        self.assertFalse(audit["T-MH"]["qualifies_implicit_chain"])

    def test_implicit_chain_rejects_any_reference_edge(self):
        reference = [
            {
                "from_id": "rail_08_art048",
                "to_id": "rail_08_art094",
                "link_type": "reference",
                "bridge_term": "",
                "df_count": 0,
            }
        ]
        bundle = FakeBundle([DUMP_CLAUSE, PENALTY_CLAUSE], links=reference)
        cases = [
            {
                "qid": "T-MH",
                "form": "single_sentence",
                "category": "implicit_multihop",
                "question": QUESTION_SINGLE,
                "required_ids": ["rail_08_art048", "rail_08_art094"],
            }
        ]
        with patch.dict(runner_module.CASE_CHAIN_KINDS, {"T-MH": "implicit_chain"}):
            with self.assertRaises(RuntimeError):
                runner_module._chain_audit(cases, bundle)

    def test_dev_cases_stay_in_declared_pool_docs(self):
        doc_ids = {
            article_id.split("_art")[0]
            for case in runner_module.DEV_CASES
            for article_id in case["required_ids"]
        }
        self.assertTrue(doc_ids <= set(runner_module.DEV_DOCS))
        self.assertEqual(len({case["qid"] for case in runner_module.DEV_CASES}), len(runner_module.DEV_CASES))
        for case in runner_module.DEV_CASES:
            self.assertTrue(case["question"].strip().endswith(("？", "?")))


if __name__ == "__main__":
    unittest.main()
