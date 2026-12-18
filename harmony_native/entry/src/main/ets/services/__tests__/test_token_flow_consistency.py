"""词流一致性：以 01-builder 冻结 tokenizer 为金标准，产出 Node 镜像夹具，供 ArkTS TokenFlow.ets 逐词核对。
另对真实语料前若干条款做端到端 tokenize 一致性覆盖（真实文本，非构造）。"""
import json
import os
import sqlite3
import unittest

import common_paths
import token_flow_ref as ref


def _write_fixture(name, payload):
    os.makedirs(common_paths.FIXTURE_DIR, exist_ok=True)
    path = os.path.join(common_paths.FIXTURE_DIR, name)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    return path


class TokenFlowConsistencyTest(unittest.TestCase):
    def test_required_article_and_decimal_variants(self):
        cases = {
            "第十六条": ["第16条"], "第１６条": ["第16条"], "第16条": ["第16条"],
            "第一六条": ["第16条"], "第０１６条": ["第16条"], "第一百零八条": ["第108条"],
            "第二十三条": ["第23条"], "第十条": ["第10条"], "第000条": ["第0条"],
        }
        for source, expected in cases.items():
            self.assertEqual(ref.extract_protected_tokens(source), expected, source)
        self.assertEqual(ref.extract_protected_tokens("3.5"), ["3.5"])
        self.assertEqual(ref.extract_protected_tokens("3.05"), ["3.05"])
        self.assertEqual(ref.extract_protected_tokens("3.5.2"), ["3.5.2"])
        self.assertEqual(ref.tokenize("按3.5、3.05、3.5.2执行")[-3:], ["3.5", "3.05", "3.5.2"])
        self.assertEqual(ref.normalize_unicode_digits("第１６条 3.０5"), "第16条 3.05")
        self.assertEqual(ref.extract_protected_tokens("第٣条"), ["第3条"])

    def test_match_expression_is_quoted_and_parameterizable(self):
        self.assertEqual(ref.build_match_expression(["第16条", "3.5"]), '"第16条" "3.5"')
        self.assertEqual(ref.build_match_expression(['a"b']), '"a""b"')

    def test_emit_fixtures_for_arkts_mirror(self):
        sample_texts = [
            "铁路旅客3.5 ABC", "铁路旅客3.5ABC", "A1B2", "铁3路",
            "第十六条 车辆应当定期检查。", "第１６条 车辆应当定期检查。", "第16条 车辆应当定期检查。",
            "限值为3.5。", "限值为3.05。", "限值为3.5.2。",
            "第一条见3.5，又见第二百条", "第１２章", "第003条", "第一百一十六条",
        ]
        # 追加真实语料前 6 条正文，做真实文本端到端一致性
        if os.path.isfile(common_paths.DB_PATH):
            conn = sqlite3.connect(f"file:{common_paths.DB_PATH}?mode=ro", uri=True)
            try:
                for row in conn.execute("SELECT text FROM clauses ORDER BY rowid LIMIT 6"):
                    sample_texts.append(row[0])
            finally:
                conn.close()

        payload = {
            "note": "expected values from frozen 01-builder token_flow (golden reference)",
            "tokenize": [{"text": t, "tokens": ref.tokenize(t)} for t in sample_texts],
            "protected": [{"text": t, "tokens": ref.extract_protected_tokens(t)} for t in sample_texts],
            "base": [{"text": t, "tokens": ref.tokenize_base(t)} for t in sample_texts],
            "match": [
                {"terms": ["第16条", "3.5"], "expression": ref.build_match_expression(["第16条", "3.5"])},
                {"terms": ['a"b'], "expression": ref.build_match_expression(['a"b'])},
            ],
            "cnNumbers": {body: ref.chinese_number_body_to_ascii(body) for body in
                          ["十六", "一六", "零一六", "十", "二十三", "一百零八", "一百一十", "一百十六", "二百五", "016"]},
        }
        self.assertGreater(len(payload["tokenize"]), 10)
        path = _write_fixture("token_cases.json", payload)
        self.assertTrue(os.path.isfile(path))


if __name__ == "__main__":
    unittest.main()