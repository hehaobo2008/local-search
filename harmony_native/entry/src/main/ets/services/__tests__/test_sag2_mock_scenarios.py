"""SAG2 控制流 Mock 验收（六场景，夹具语料 + 可注入 decide_fn，与 ArkTS Sag2RetrievalFlow 同构）。
场景：单条闭环 / 二跳池外新增 / 缺证 PARTIAL / 拒答 NO_SUPPORT / 越权 ID / 版本冲突。
同时产出 validator_cases.json 供 ArkTS Sag2DecisionValidator.ets 镜像核对。"""
import json
import os
import unittest

import common_paths
import sag2_flow_ref as flow

CLAUSES = [
    {"rowid": 1, "article_id": "A1", "doc_id": "d_rail", "doc_title": "铁路质量规定", "version_id": "v1",
     "scope_tag": "d_rail:v1", "article_no": "第十六条", "chapter": "第二章",
     "text": "铁路工程竣工验收由建设单位组织，验收合格后办理备案。", "pdf_page_start": 4, "source_url": "https://e/1"},
    {"rowid": 2, "article_id": "A2", "doc_id": "d_rail", "doc_title": "铁路质量规定", "version_id": "v1",
     "scope_tag": "d_rail:v1", "article_no": "第十七条", "chapter": "第二章",
     "text": "建设单位应当收集整理工程档案资料并移交。", "pdf_page_start": 5, "source_url": "https://e/2"},
    {"rowid": 3, "article_id": "A3", "doc_id": "d_rail", "doc_title": "铁路质量规定", "version_id": "v1",
     "scope_tag": "d_rail:v1", "article_no": "第三十条", "chapter": "第三章",
     "text": "监督取样应有监理人员在场，检测记录应当签字确认。", "pdf_page_start": 8, "source_url": "https://e/3"},
    {"rowid": 4, "article_id": "B1", "doc_id": "d_build", "doc_title": "建设工程条例", "version_id": "v1",
     "scope_tag": "d_build:v1", "article_no": "第二十九条", "chapter": "第四章",
     "text": "施工单位应当对检测结果负责并保存记录。", "pdf_page_start": 6, "source_url": "https://e/4"},
    {"rowid": 5, "article_id": "C1", "doc_id": "d_conf", "doc_title": "质量保修办法", "version_id": "v1",
     "scope_tag": "d_conf:v1", "article_no": "第五条", "chapter": "第一章",
     "text": "质量保修期限按合同约定执行，一般为两年。", "pdf_page_start": 2, "source_url": "https://e/5"},
    {"rowid": 6, "article_id": "C2", "doc_id": "d_conf", "doc_title": "质量保修办法", "version_id": "v2",
     "scope_tag": "d_conf:v2", "article_no": "第五条", "chapter": "第一章",
     "text": "质量保修期限按合同约定执行，通常为三年。", "pdf_page_start": 2, "source_url": "https://e/6"},
    {"rowid": 7, "article_id": "D1", "doc_id": "d_other", "doc_title": "其他规定", "version_id": "v1",
     "scope_tag": "d_other:v1", "article_no": "第六十六条", "chapter": "罚则",
     "text": "违反本规定应当责令改正并处罚款。", "pdf_page_start": 9, "source_url": "https://e/7"},
]

LINKS = [
    {"from_id": "A1", "to_id": "A3", "link_type": "reference", "bridge_term": "", "df_count": 0},
]


def _raw(status, ids, roles=None, bridge="", missing=""):
    return json.dumps({"status": status, "selected_ids": ids, "roles": roles or {},
                       "bridge_query": bridge, "missing_aspect": missing}, ensure_ascii=False)


def _src_of(pool, rowid):
    for entry in pool:
        if entry["rowid"] == rowid:
            return entry["sourceId"]
    raise AssertionError("rowid %d not in pool" % rowid)


def _reader():
    return flow.FixtureReader(CLAUSES, LINKS)


class Sag2MockScenarioTest(unittest.TestCase):
    def test_single_complete(self):
        reader = _reader()

        def decide(stage, query, bridge, pool, hop):
            sid = _src_of(pool, 1)
            return _raw("COMPLETE", [sid], {sid: "主条"}), False, 12

        result = flow.run_flow(reader, None, decide, "竣工验收 建设单位 备案")
        self.assertEqual(result["mode"], "single")
        self.assertEqual(len(result["groups"]), 1)
        self.assertEqual(len(result["groups"][0]["items"]), 1)
        self.assertEqual(result["groups"][0]["completeness"], "COMPLETE")
        self.assertEqual(result["groups"][0]["summary"]["status"], "idle")

    def test_hop2_new_candidate_outside_pool(self):
        reader = _reader()
        hop1_rows = {}

        def decide(stage, query, bridge, pool, hop):
            if stage == "initial":
                hop1_rows["rows"] = {entry["rowid"] for entry in pool}
                return _raw("NEED_HOP", [], {}, bridge="监督取样"), False, 12
            ids = [entry["sourceId"] for entry in pool]
            return _raw("COMPLETE", ids, {ids[0]: "入口", ids[-1]: "二跳补证"}), False, 12

        result = flow.run_flow(reader, None, decide, "竣工验收 备案", {"hop1_top": 1})
        self.assertEqual(result["mode"], "group")
        items = [item for group in result["groups"] for item in group["items"]]
        self.assertEqual(len(items), 2)
        hop2_items = [item for item in items if item["hop"] == 2]
        self.assertEqual(len(hop2_items), 1)
        self.assertEqual(hop2_items[0]["article_id"], "A3")
        self.assertTrue(any(item["hop"] == 1 for item in items))
        hop2_rowids = flow._retrieve_hop2(reader, "监督取样",
                         [{"sourceId": "S1", "rowid": 1, "hop": 1}], {1}, flow.DEFAULT_OPTIONS)
        self.assertTrue(hop2_rowids)
        self.assertNotIn(hop2_rowids[0], hop1_rows["rows"])

    def test_partial_with_missing_note(self):
        reader = _reader()

        def decide(stage, query, bridge, pool, hop):
            sid = _src_of(pool, 1)
            return _raw("PARTIAL", [sid], {sid: "部分证据"}, missing="缺少权限条款一环"), False, 12

        result = flow.run_flow(reader, None, decide, "竣工验收 建设单位")
        self.assertEqual(result["mode"], "group")
        group = result["groups"][0]
        self.assertEqual(group["completeness"], "PARTIAL")
        self.assertEqual(group.get("missing_note"), "缺少权限条款一环")

    def test_no_support_returns_no_candidates(self):
        reader = _reader()

        def decide(stage, query, bridge, pool, hop):
            return _raw("NO_SUPPORT", [], {}, missing=""), False, 12

        result = flow.run_flow(reader, None, decide, "量子纠缠 波函数 坍缩")
        self.assertEqual(result["mode"], "no_support")
        self.assertEqual(result["groups"], [])

    def test_unauthorized_id_rejected(self):
        reader = _reader()

        def decide(stage, query, bridge, pool, hop):
            if stage == "initial":
                sid = _src_of(pool, 1)
                return _raw("COMPLETE", [sid], {sid: "入口"}), False, 12
            return _raw("COMPLETE", ["S99"], {"S99": "越权"}), False, 12

        result = flow.run_flow(reader, None, decide, "竣工验收 备案")
        self.assertEqual(result["mode"], "no_support")
        self.assertEqual(result["groups"], [])
        self.assertIn("id_not_authorized", result.get("notice", ""))

    def test_version_conflict_rejected(self):
        reader = _reader()

        def decide(stage, query, bridge, pool, hop):
            if stage == "initial":
                sid = _src_of(pool, 5)
                return _raw("COMPLETE", [sid], {sid: "旧版"}), False, 12
            ids = [_src_of(pool, 5), _src_of(pool, 6)]
            return _raw("COMPLETE", ids, {ids[0]: "旧版", ids[1]: "新版"}), False, 12

        result = flow.run_flow(reader, None, decide, "质量保修期限 合同约定")
        self.assertEqual(result["mode"], "no_support")
        self.assertIn("version_conflict", result.get("notice", ""))

    def test_emit_validator_fixtures(self):
        cases = []

        def add(decision, ctx, expected_code):
            cases.append({"decision": decision, "ctx": ctx, "expected_code": expected_code})

        base_ctx = {"authorized_ids": ["S1", "S2"], "candidates": [
            {"sourceId": "S1", "docId": "d1", "versionId": "v1", "scopeTag": "s1"},
            {"sourceId": "S2", "docId": "d1", "versionId": "v2", "scopeTag": "s2"}],
            "hop": 1, "max_hops": 2, "token_count": 12, "token_budget": 50, "truncated": False}

        add({"status": "COMPLETE", "selected_ids": ["S1"], "roles": {"S1": "x"}, "bridge_query": "", "missing_aspect": ""}, base_ctx, "")
        add({"status": "COMPLETE", "selected_ids": ["S99"], "roles": {}, "bridge_query": "", "missing_aspect": ""}, base_ctx, "id_not_authorized")
        add({"status": "COMPLETE", "selected_ids": ["S1", "S1"], "roles": {}, "bridge_query": "", "missing_aspect": ""}, base_ctx, "duplicate_id")
        add({"status": "NEED_HOP", "selected_ids": [], "roles": {}, "bridge_query": "", "missing_aspect": ""}, base_ctx, "need_hop_missing_bridge")
        add({"status": "PARTIAL", "selected_ids": ["S1"], "roles": {}, "bridge_query": "", "missing_aspect": ""}, base_ctx, "partial_missing_aspect")
        add({"status": "PARTIAL", "selected_ids": [], "roles": {}, "bridge_query": "", "missing_aspect": "缺"}, base_ctx, "partial_without_selection")
        add({"status": "NO_SUPPORT", "selected_ids": ["S1"], "roles": {}, "bridge_query": "", "missing_aspect": ""}, base_ctx, "no_support_has_candidates")
        add({"status": "COMPLETE", "selected_ids": ["S1", "S2"], "roles": {}, "bridge_query": "", "missing_aspect": ""}, base_ctx, "version_conflict")
        add({"status": "COMPLETE", "selected_ids": ["S1"], "roles": {"S2": "x"}, "bridge_query": "", "missing_aspect": ""}, base_ctx, "role_key_not_selected")
        add({"status": "COMPLETE", "selected_ids": [], "roles": {}, "bridge_query": "", "missing_aspect": ""}, base_ctx, "complete_without_selection")
        token_ctx = dict(base_ctx); token_ctx["token_count"] = 60
        add({"status": "COMPLETE", "selected_ids": ["S1"], "roles": {}, "bridge_query": "", "missing_aspect": ""}, token_ctx, "token_budget")
        trunc_ctx = dict(base_ctx); trunc_ctx["truncated"] = True
        add({"status": "COMPLETE", "selected_ids": ["S1"], "roles": {}, "bridge_query": "", "missing_aspect": ""}, trunc_ctx, "truncated_output")

        # 用参考校验器确认期望，避免夹具漂移
        for case in cases:
            ok, code = flow.validate_decision(case["decision"], case["ctx"])
            self.assertEqual(code, case["expected_code"])

        os.makedirs(common_paths.FIXTURE_DIR, exist_ok=True)
        with open(os.path.join(common_paths.FIXTURE_DIR, "validator_cases.json"), "w", encoding="utf-8") as handle:
            json.dump(cases, handle, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    unittest.main()