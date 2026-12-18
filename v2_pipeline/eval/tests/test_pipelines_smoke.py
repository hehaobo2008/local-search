"""五条管线的规则后端冒烟测试（不依赖模型，标准库 unittest，明确为装置测试）。"""

import shutil
import tempfile
import unittest

from v2_pipeline.eval.contract import validate_answer_group
from v2_pipeline.eval.corpus_source import (
    build_clause_links,
    build_external_references,
    load_relations,
    load_verified_corpus,
)
from v2_pipeline.eval.pipelines import PIPELINES, PipelineRunner
from v2_pipeline.eval.retrieval import PcRetriever


class PipelinesSmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.bundle = load_verified_corpus()
        except Exception as exc:
            raise unittest.SkipTest("local corpus asset unavailable: %s" % exc)
        relations = load_relations()
        links, _ = build_clause_links(cls.bundle, relations)
        refs = build_external_references(relations)
        cls.tmpdir = tempfile.mkdtemp(prefix="sag2_eval_smoke_")
        retriever = PcRetriever(cls.bundle, cls.tmpdir, enable_dense=False)
        cls.runner = PipelineRunner(retriever, links, refs, decision_backend="rules")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def test_all_pipelines_validate_for_single_and_no_answer(self):
        allowed = set(self.bundle.by_id)
        for pipeline in PIPELINES:
            for question in (
                "工程里要用没有国家标准的新材料，建设单位必须拿到哪种机构出的检测报告？",
                "公路工程监理单位的资质等级是怎么划分的？",
            ):
                with self.subTest(pipeline=pipeline, question=question):
                    output = self.runner.answer(pipeline, question)
                    errors = validate_answer_group(output["result"], allowed_item_ids=allowed)
                    self.assertEqual(errors, [])
                    self.assertEqual(output["result"]["query"], question)
                    self.assertIsInstance(output["result"]["timings_ms"], dict)

    def test_group_and_sag2_hop_diagnostics_present(self):
        question = (
            "工地出了质量事故，还伤了人，该按哪套规定去调查处理？"
            "我们必须在多长时间内报到地区铁路监督管理局？"
        )
        for pipeline in ("group_same_pool", "group_plus_sag2", "sag2_local_original"):
            with self.subTest(pipeline=pipeline):
                output = self.runner.answer(pipeline, question)
                diagnostics = output["diagnostics"]
                self.assertIn("hop1_top10", diagnostics)
                if pipeline != "group_same_pool":
                    self.assertIn("decision", diagnostics)
                    self.assertIn(
                        diagnostics["decision"]["status"],
                        ("COMPLETE", "NEED_HOP", "PARTIAL", "NO_SUPPORT"),
                    )


if __name__ == "__main__":
    unittest.main()