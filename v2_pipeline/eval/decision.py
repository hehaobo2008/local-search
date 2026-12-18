"""SAG2 一跳决策与二跳触发（规则后端 / 本地模型后端）。

规则后端（rules）仅使用题面、候选条款与库内关联边，不读取 gold。
模型后端只调用本机 Ollama；输出按 contracts/sag2_decision.gbnf 的结构校验，
非法输出直接拒收并记录，不做静默修补。
"""

from __future__ import annotations

import re

from .contract import content_terms
from .local_model import InvalidModelOutput, ModelCall, ModelUnavailable, parse_json_loose

STATUSES = ("COMPLETE", "NEED_HOP", "PARTIAL", "NO_SUPPORT")
VERSION_YEARS = {
    "rail_quality": {"2015": "published_2015_03_12", "2021": "amended_2021_12_23"},
    "construction_quality": {"2017": "revised_2017_10_07", "2019": "revised_2019_04_23"},
}


BRIDGE_EXPANSIONS = [
    (
        ("干完", "交出去", "交上去", "打招呼", "交什么"),
        ("竣工验收", "备案", "通知", "运营安全评估"),
    ),
    (
        ("往下传", "埋起来", "查验", "交代到班组"),
        ("技术交底", "隐蔽工程", "签认"),
    ),
    (
        ("说一声", "多久之内", "出了事"),
        ("质量事故", "24小时", "报告"),
    ),
    (
        ("收尾", "档案", "结构上要留", "现场怎么取", "送到"),
        ("试块", "现场取样", "检测"),
    ),
    (
        ("没资质", "罚款", "标准"),
        ("资质等级", "罚款"),
    ),
]

COMMON_TERMS = {
    "工程", "单位", "规定", "要求", "什么", "怎么", "哪些", "多少", "时候",
    "我们", "你们", "他们", "这个", "那个", "还是", "或者", "以及",
}


def expand_bridge_query(question: str) -> str:
    """规则后端的二跳桥接查询：固定领域词表扩展，不读取 gold。"""
    expanded: list[str] = []
    for triggers, terms in BRIDGE_EXPANSIONS:
        if any(trigger in question for trigger in triggers):
            for term in terms:
                if term not in expanded:
                    expanded.append(term)
    if expanded:
        return " ".join(expanded)
    segments = [part.strip() for part in re.split(r"[？?]", question) if part.strip()]
    return segments[-1] if len(segments) > 1 else question


def interrogative_count(question: str) -> int:
    return question.count("？") + question.count("?")


def multi_aspect(question: str) -> bool:
    if interrogative_count(question) >= 2:
        return True
    return bool(re.search(r"(还|又|以及|同时|另外)", question)) and interrogative_count(question) >= 1


def candidate_coverage(question: str, candidates: list[dict], top_n: int = 3) -> dict:
    terms = [term for term in content_terms(question) if len(term) >= 2]
    if not terms:
        terms = content_terms(question)
    text = "".join(candidate["text"] for candidate in candidates[:top_n])
    hits = [term for term in terms if term in text]
    return {
        "terms": len(terms),
        "hits": len(hits),
        "ratio": round(len(hits) / len(terms), 4) if terms else 0.0,
        "hit_terms": hits[:12],
    }


def _version_gap(question: str) -> dict | None:
    for doc_id, years in VERSION_YEARS.items():
        for year in years:
            if year in question and years[year] != ("amended_2021_12_23" if doc_id == "rail_quality" else "revised_2019_04_23"):
                return {
                    "doc_id": doc_id,
                    "requested_year": year,
                    "locked_version": "amended_2021_12_23" if doc_id == "rail_quality" else "revised_2019_04_23",
                }
    return None


def expandable_links(
    selected_ids: list[str],
    links: list[dict],
    excluded_ids: set[str],
    limit: int = 4,
) -> list[dict]:
    priority = {"reference": 0, "term_bridge": 1, "neighbor": 2}
    selected = set(selected_ids)
    rows = []
    for link in links:
        if link["from_id"] not in selected:
            continue
        if link["from_id"] == link["to_id"]:
            continue
        if link["to_id"] in excluded_ids or link["to_id"] in selected:
            continue
        rows.append(
            {
                "from_id": link["from_id"],
                "to_id": link["to_id"],
                "link_type": link["link_type"],
                "bridge_term": link.get("bridge_term", ""),
                "priority": priority.get(link["link_type"], 9),
            }
        )
    rows.sort(key=lambda row: (row["priority"], row["from_id"], row["to_id"], row["bridge_term"]))
    deduped = []
    seen = set()
    for row in rows:
        if row["to_id"] in seen:
            continue
        seen.add(row["to_id"])
        deduped.append(row)
        if len(deduped) >= limit:
            break
    return deduped


def decide_rules(
    question: str,
    candidates: list[dict],
    links: list[dict],
    external_refs: dict,
    selection_limit: int = 3,
) -> dict:
    coverage = candidate_coverage(question, candidates)
    multi = multi_aspect(question)
    selected = [candidate["article_id"] for candidate in candidates[:selection_limit]]
    top = candidates[0] if candidates else None
    diagnostics = {
        "backend": "rules",
        "multi_aspect": multi,
        "interrogatives": interrogative_count(question),
        "candidate_coverage": coverage,
        "selection_limit": selection_limit,
    }
    if not top or coverage["ratio"] < 0.08:
        return {
            "status": "NO_SUPPORT",
            "selected_ids": [],
            "roles": {},
            "bridge_query": "",
            "missing_aspect": "候选条款未覆盖题面关键内容",
            "diagnostics": diagnostics,
            "_reason": "candidate_coverage_below_0.08",
        }
    version_gap = _version_gap(question)
    if version_gap:
        diagnostics["version_gap"] = version_gap
        return {
            "status": "PARTIAL",
            "selected_ids": selected[:1],
            "roles": {},
            "bridge_query": "",
            "missing_aspect": "%s 版条文未入索引" % version_gap["requested_year"],
            "diagnostics": diagnostics,
            "_reason": "requested_version_not_indexed",
        }
    refs = external_refs.get(top["article_id"], [])
    if refs and multi:
        diagnostics["external_refs"] = refs
        return {
            "status": "PARTIAL",
            "selected_ids": selected[:1],
            "roles": {},
            "bridge_query": "",
            "missing_aspect": "外部规定内容未入库：%s" % "; ".join(ref["label"] for ref in refs),
            "diagnostics": diagnostics,
            "_reason": "external_document_content_missing",
        }
    top_coverage = candidate_coverage(question, [top], top_n=1)["ratio"]
    diagnostics["top1_coverage"] = top_coverage
    links_out = expandable_links(selected[:1], links, excluded_ids=set(), limit=4)
    bridge_query = expand_bridge_query(question)
    diagnostics["bridge_query"] = bridge_query
    diagnostics["hop2_link_candidates"] = links_out
    if multi and top_coverage < 0.45:
        return {
            "status": "NEED_HOP",
            "selected_ids": selected[:1],
            "roles": {},
            "bridge_query": bridge_query,
            "missing_aspect": "",
            "diagnostics": diagnostics,
            "_reason": "multi_aspect_top1_coverage_below_0.45",
        }
    return {
        "status": "COMPLETE",
        "selected_ids": selected,
        "roles": {},
        "bridge_query": "",
        "missing_aspect": "",
        "diagnostics": diagnostics,
        "_reason": "coverage_sufficient",
    }


DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": list(STATUSES)},
        "selected_ids": {
            "type": "array",
            "items": {"type": "string", "pattern": "^S[1-9][0-9]?$"},
        },
        "roles": {"type": "object"},
        "bridge_query": {"type": "string"},
        "missing_aspect": {"type": "string"},
    },
    "required": ["status", "selected_ids", "roles", "bridge_query", "missing_aspect"],
}


def build_decision_prompt(question: str, candidates: list[dict]) -> tuple[str, dict]:
    mapping = {}
    lines = [
        "你是本地条款检索决策器。只能从下列候选中选择，不得编造，不得跨版本拼接。",
        "问题：" + question,
        "候选：",
    ]
    for index, candidate in enumerate(candidates, start=1):
        source_id = "S%d" % index
        mapping[source_id] = candidate["article_id"]
        lines.append(
            "[%s] %s｜%s｜%s"
            % (source_id, candidate["article_no"], candidate["chapter"], candidate["text"])
        )
    lines.extend(
        [
            "输出 JSON：{\"status\":\"COMPLETE|NEED_HOP|PARTIAL|NO_SUPPORT\","
            "\"selected_ids\":[\"S1\"],\"roles\":{\"S1\":\"角色\"},"
            "\"bridge_query\":\"\",\"missing_aspect\":\"\"}",
            "规则：NEED_HOP 必须填 bridge_query；PARTIAL 必须填 missing_aspect；"
            "NO_SUPPORT 时 selected_ids 为空；最多二跳；selected_ids 不得重复。",
        ]
    )
    return "\n".join(lines), mapping


def validate_decision(parsed: dict, mapping: dict) -> tuple[dict, list[str]]:
    errors = []
    if not isinstance(parsed, dict):
        return {}, ["not_object"]
    status = parsed.get("status")
    if status not in STATUSES:
        errors.append("status_invalid")
    selected = parsed.get("selected_ids")
    if not isinstance(selected, list):
        errors.append("selected_ids_not_array")
        selected = []
    if len(selected) != len(set(selected)):
        errors.append("selected_ids_duplicate")
    if len(selected) > 3:
        errors.append("selected_ids_more_than_3")
    for source_id in selected:
        if source_id not in mapping:
            errors.append("selected_id_not_in_candidates:%s" % source_id)
    roles = parsed.get("roles")
    if not isinstance(roles, dict):
        errors.append("roles_not_object")
        roles = {}
    for key in roles:
        if key not in selected:
            errors.append("role_key_not_selected:%s" % key)
    bridge = parsed.get("bridge_query", "")
    missing = parsed.get("missing_aspect", "")
    if not isinstance(bridge, str):
        errors.append("bridge_query_not_string")
        bridge = ""
    if not isinstance(missing, str):
        errors.append("missing_aspect_not_string")
        missing = ""
    if status == "NEED_HOP" and not bridge.strip():
        errors.append("need_hop_requires_bridge_query")
    if status == "PARTIAL" and not missing.strip():
        errors.append("partial_requires_missing_aspect")
    if status == "NO_SUPPORT" and selected:
        errors.append("no_support_requires_empty_selected")
    return (
        {
            "status": status,
            "selected_ids": [mapping[source_id] for source_id in selected if source_id in mapping],
            "roles": {mapping[key]: value for key, value in roles.items() if key in mapping},
            "bridge_query": bridge,
            "missing_aspect": missing,
            "_source_ids": selected,
            "_mapping": mapping,
        },
        errors,
    )


def decide_model(
    client,
    question: str,
    candidates: list[dict],
    retries: int = 1,
) -> tuple[dict, list[ModelCall], dict]:
    calls: list[ModelCall] = []
    prompt, mapping = build_decision_prompt(question, candidates)
    last_errors = []
    for attempt in range(retries + 1):
        call = client.generate(prompt, format_schema=DECISION_SCHEMA, max_tokens=260)
        calls.append(call)
        parsed = call.parsed or parse_json_loose(call.response)
        if parsed is None:
            last_errors = [call.error or call.invalid_reason or "response_not_json"]
            continue
        decision, errors = validate_decision(parsed, mapping)
        if not errors:
            decision["diagnostics"] = {"backend": "model", "model": client.model}
            decision["_reason"] = "model_decision"
            return decision, calls, {"mapping": mapping, "errors": []}
        last_errors = errors
    return (
        {
            "status": "NO_SUPPORT",
            "selected_ids": [],
            "roles": {},
            "bridge_query": "",
            "missing_aspect": "决策模型输出非法，按无支持处理",
            "diagnostics": {"backend": "model", "model": client.model, "invalid": last_errors},
            "_reason": "invalid_model_decision",
        },
        calls,
        {"mapping": mapping, "errors": last_errors},
    )