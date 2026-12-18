"""五条 PC 对照管线。

  1. bm25_single         纯 BM25 Top-1，单条闭环；
  2. single_rrf          单条 RRF Top-1；
  3. group_same_pool     与 single_rrf 同一候选池（Top-10）的组排序，无 SAG2；
  4. group_plus_sag2     组排序 + SAG2 二跳（首跳组 + 关联边补证）；
  5. sag2_local_original SAG2 本地原版：候选池直接一跳决策 + 可选二跳。

管线只接收自然语言问题字符串，不读取 gold、题型或必需条款。评分在 scoring.py
单独进行，确保“系统运行前冻结、运行后才读 gold”的隔离边界。
"""

from __future__ import annotations

import time

from .decision import decide_model, decide_rules, expandable_links, multi_aspect
from .retrieval import PcRetriever

PIPELINES = (
    "bm25_single",
    "single_rrf",
    "group_same_pool",
    "group_plus_sag2",
    "sag2_local_original",
)

GROUP_MAX_ITEMS = 3
HOP2_MAX_ITEMS = 2
SNIPPET_CHARS = 160


def _item(clause: dict, source_id: str, hop: int) -> dict:
    snippet = clause["text"][:SNIPPET_CHARS]
    return {
        "source_id": source_id,
        "role_tag": "证据",
        "article_id": clause["article_id"],
        "doc_id": clause["doc_id"],
        "doc_title": clause["doc_title"],
        "version_id": clause["version_id"],
        "article_no": clause["article_no"],
        "snippet": snippet,
        "full_text": clause["text"],
        "hop": hop,
        "chapter": clause["chapter"],
        "pdf_page_start": clause["pdf_page_start"],
        "source_url": clause["source_url"],
        "truncated": len(snippet) < len(clause["text"]),
    }


def _group(items: list[dict], completeness: str, missing_note: str = "", group_id: str = "G1") -> dict:
    cited = [item["source_id"] for item in items]
    group = {
        "group_id": group_id,
        "scenario_label": "条款证据组",
        "completeness": completeness,
        "items": items,
        "summary": {
            "status": "done",
            "text": "依据 [%s] 的条款内容。" % cited[0],
            "cited_ids": cited,
        },
    }
    if completeness == "PARTIAL":
        group["missing_note"] = missing_note or "缺证内容未入库"
    return group


def _no_support(notice: str = "") -> dict:
    result = {"mode": "no_support", "groups": []}
    if notice:
        result["notice"] = notice
    return result


class PipelineRunner:
    def __init__(
        self,
        retriever: PcRetriever,
        links: list[dict],
        external_refs: dict,
        decision_backend: str = "rules",
        decision_client=None,
    ):
        self.retriever = retriever
        self.links = links
        self.external_refs = external_refs
        self.decision_backend = decision_backend
        self.decision_client = decision_client
        self.links_from: dict[str, list[dict]] = {}
        for link in links:
            self.links_from.setdefault(link["from_id"], []).append(link)

    # ------------------------------------------------------------------ utils
    def _hop1(self, question: str):
        started = time.perf_counter()
        rows = self.retriever.ranking_rrf(question, top_k=10)
        candidates = self.retriever.enrich(rows, source="hop1")
        elapsed = (time.perf_counter() - started) * 1000.0
        return candidates, round(elapsed, 3)

    def _bm25_top1(self, question: str):
        started = time.perf_counter()
        rows = self.retriever.ranking_bm25(question, top_k=1)
        candidates = self.retriever.enrich(rows, source="bm25")
        return candidates, round((time.perf_counter() - started) * 1000.0, 3)

    def _rrf_top1(self, question: str):
        candidates, elapsed = self._hop1(question)
        return candidates[:1], elapsed

    def _group_rank(self, candidates: list[dict]) -> list[dict]:
        groups: dict[tuple, list[dict]] = {}
        for candidate in candidates:
            key = (candidate["doc_id"], candidate["version_id"])
            groups.setdefault(key, []).append(candidate)
        ranked = sorted(
            groups.items(),
            key=lambda item: (-max(c["score"] for c in item[1]), item[0][0], item[0][1]),
        )
        top_items = sorted(ranked[0][1], key=lambda c: (-c["score"], c["article_id"]))
        return top_items[:GROUP_MAX_ITEMS]

    def _decide(self, question: str, candidates: list[dict], selection_limit: int):
        started = time.perf_counter()
        if self.decision_backend == "ollama" and self.decision_client is not None:
            decision, calls, meta = decide_model(self.decision_client, question, candidates)
        else:
            decision = decide_rules(
                question,
                candidates,
                self.links,
                self.external_refs,
                selection_limit=selection_limit,
            )
            calls = []
            meta = {"mapping": {}, "errors": []}
        elapsed = (time.perf_counter() - started) * 1000.0
        return decision, calls, meta, round(elapsed, 3)

    def _expand_hop2(
        self,
        question: str,
        seed_ids: list[str],
        hop1_ids: set[str],
        bridge_query: str = "",
    ) -> tuple[list[dict], list[dict], float]:
        started = time.perf_counter()
        hop2 = []
        seen: set[str] = set()
        trace: list[dict] = []
        excluded = set(hop1_ids) | set(seed_ids)

        # 二跳优先使用 SAG2 的 bridge_query；只有它取不到新条款时才用显式/术语边，
        # generic neighbor 边不得冒充补证依据。
        if bridge_query:
            rows = self.retriever.ranking_rrf(bridge_query, top_k=10)
            for row in rows:
                article_id = row["article_id"]
                if article_id in excluded or article_id in seen:
                    continue
                clause = self.retriever.bundle.clause(article_id)
                seen.add(article_id)
                trace.append(
                    {
                        "from_id": "|".join(seed_ids),
                        "to_id": article_id,
                        "link_type": "bridge_query",
                        "bridge_term": bridge_query,
                        "priority": 0,
                    }
                )
                hop2.append(
                    {
                        "article_id": clause["article_id"],
                        "doc_id": clause["doc_id"],
                        "doc_title": clause["doc_title"],
                        "version_id": clause["version_id"],
                        "article_no": clause["article_no"],
                        "chapter": clause["chapter"],
                        "text": clause["text"],
                        "score": float(row.get("score", 0.0)),
                        "source": "hop2_bridge_query",
                        "link_type": "bridge_query",
                        "bridge_term": bridge_query,
                        "from_id": "|".join(seed_ids),
                    }
                )
                break

        if len(hop2) < HOP2_MAX_ITEMS:
            links = expandable_links(
                seed_ids,
                self.links,
                excluded_ids=excluded | seen,
                limit=HOP2_MAX_ITEMS * 2,
            )
            for link in links:
                if len(hop2) >= HOP2_MAX_ITEMS:
                    break
                if link["link_type"] == "neighbor":
                    continue
                clause = self.retriever.bundle.clause(link["to_id"])
                if clause["article_id"] in seen:
                    continue
                seen.add(clause["article_id"])
                trace.append(link)
                hop2.append(
                    {
                        "article_id": clause["article_id"],
                        "doc_id": clause["doc_id"],
                        "doc_title": clause["doc_title"],
                        "version_id": clause["version_id"],
                        "article_no": clause["article_no"],
                        "chapter": clause["chapter"],
                        "text": clause["text"],
                        "score": 0.0,
                        "source": "hop2_link",
                        "link_type": link["link_type"],
                        "bridge_term": link["bridge_term"],
                        "from_id": link["from_id"],
                    }
                )
        elapsed = round((time.perf_counter() - started) * 1000.0, 3)
        return hop2, trace, elapsed

    def _needs_partial_after_hop(
        self, question: str, article_ids: list[str], hop2_ids: list[str]
    ) -> tuple[bool, str]:
        refs = []
        for article_id in article_ids + hop2_ids:
            refs.extend(self.external_refs.get(article_id, []))
        if refs and multi_aspect(question):
            return True, "外部规定内容未入库：%s" % "; ".join(ref["label"] for ref in refs)
        return False, ""

    # -------------------------------------------------------------- pipelines
    def bm25_single(self, question: str) -> dict:
        candidates, elapsed = self._bm25_top1(question)
        if not candidates:
            return {
                "result": _no_support("BM25 无候选"),
                "model_calls": [],
                "diagnostics": {"backend": "none", "hop1_top10": []},
                "timings": {"hop1_retrieve": elapsed, "total_to_cards": elapsed},
            }
        item = _item(candidates[0], "S1", hop=1)
        result = {"mode": "single", "groups": [_group([item], "COMPLETE")]}
        return {
            "result": result,
            "model_calls": [],
            "diagnostics": {"backend": "none", "hop1_top10": [c["article_id"] for c in candidates]},
            "timings": {"hop1_retrieve": elapsed, "total_to_cards": elapsed},
        }

    def single_rrf(self, question: str) -> dict:
        candidates, elapsed = self._rrf_top1(question)
        if not candidates:
            return {
                "result": _no_support("RRF 无候选"),
                "model_calls": [],
                "diagnostics": {"backend": "none", "hop1_top10": []},
                "timings": {"hop1_retrieve": elapsed, "total_to_cards": elapsed},
            }
        item = _item(candidates[0], "S1", hop=1)
        result = {"mode": "single", "groups": [_group([item], "COMPLETE")]}
        return {
            "result": result,
            "model_calls": [],
            "diagnostics": {"backend": "none", "hop1_top10": [c["article_id"] for c in candidates]},
            "timings": {"hop1_retrieve": elapsed, "total_to_cards": elapsed},
        }

    def group_same_pool(self, question: str) -> dict:
        candidates, elapsed = self._hop1(question)
        if not candidates:
            return {
                "result": _no_support("同候选池无候选"),
                "model_calls": [],
                "diagnostics": {"backend": "none", "hop1_top10": []},
                "timings": {"hop1_retrieve": elapsed, "total_to_cards": elapsed},
            }
        top_items = self._group_rank(candidates)
        items = [_item(c, "S%d" % index, hop=1) for index, c in enumerate(top_items, start=1)]
        mode = "single" if len(items) == 1 else "group"
        result = {"mode": mode, "groups": [_group(items, "COMPLETE")]}
        return {
            "result": result,
            "model_calls": [],
            "diagnostics": {
                "backend": "none",
                "hop1_top10": [c["article_id"] for c in candidates],
                "group_items": [c["article_id"] for c in top_items],
            },
            "timings": {"hop1_retrieve": elapsed, "total_to_cards": elapsed},
        }

    def group_plus_sag2(self, question: str) -> dict:
        candidates, hop1_ms = self._hop1(question)
        if not candidates:
            return {
                "result": _no_support("组排序无候选"),
                "model_calls": [],
                "diagnostics": {"backend": self.decision_backend, "hop1_top10": []},
                "timings": {"hop1_retrieve": hop1_ms, "total_to_cards": hop1_ms},
            }
        top_items = self._group_rank(candidates)
        decision, calls, meta, decide_ms = self._decide(question, top_items, selection_limit=3)
        status = decision["status"]
        hop1_ids = [c["article_id"] for c in candidates]
        start_ids = decision.get("selected_ids") or [c["article_id"] for c in top_items]
        timings = {"hop1_retrieve": hop1_ms, "hop1_decide": decide_ms}
        hop2_ms = 0.0
        hop2 = []
        if status == "NO_SUPPORT":
            total = hop1_ms + decide_ms + hop2_ms
            timings["total_to_cards"] = round(total, 3)
            return {
                "result": _no_support("SAG2 决策无支持"),
                "model_calls": calls,
                "diagnostics": {
                    "backend": self.decision_backend,
                    "decision": decision,
                    "hop1_top10": hop1_ids,
                    "group_items": [c["article_id"] for c in top_items],
                    "hop2_added": [],
                },
                "timings": timings,
            }
        if status == "PARTIAL":
            clause = self.retriever.bundle.clause(start_ids[0] if start_ids else candidates[0]["article_id"])
            items = [_item(clause, "S1", hop=1)]
            total = hop1_ms + decide_ms + hop2_ms
            timings["total_to_cards"] = round(total, 3)
            return {
                "result": {
                    "mode": "group",
                    "groups": [_group(items, "PARTIAL", missing_note=decision.get("missing_aspect", ""))],
                },
                "model_calls": calls,
                "diagnostics": {
                    "backend": self.decision_backend,
                    "decision": decision,
                    "hop1_top10": hop1_ids,
                    "group_items": [c["article_id"] for c in top_items],
                    "hop2_added": [],
                },
                "timings": timings,
            }
        if status == "NEED_HOP":
            hop2, hop2_links, hop2_ms = self._expand_hop2(
                question,
                start_ids[:1],
                set(hop1_ids),
                decision.get("bridge_query", ""),
            )
            if not hop2:
                total = hop1_ms + decide_ms + hop2_ms
                timings["hop2_retrieve"] = hop2_ms
                timings["total_to_cards"] = round(total, 3)
                clause = self.retriever.bundle.clause(start_ids[0])
                return {
                    "result": {
                        "mode": "group",
                        "groups": [
                            _group(
                                [_item(clause, "S1", hop=1)],
                                "PARTIAL",
                                missing_note="二跳未找到库内补证条款",
                            )
                        ],
                    },
                    "model_calls": calls,
                    "diagnostics": {
                        "backend": self.decision_backend,
                        "decision": decision,
                        "hop1_top10": hop1_ids,
                        "group_items": [c["article_id"] for c in top_items],
                        "hop2_links": hop2_links,
                        "hop2_added": [],
                    },
                    "timings": timings,
                }
        # COMPLETE / NEED_HOP with hop2
        ordered = []
        seen = set()
        for article_id in start_ids + [row["article_id"] for row in hop2]:
            if article_id in seen:
                continue
            seen.add(article_id)
            ordered.append(article_id)
        ordered = ordered[: GROUP_MAX_ITEMS + HOP2_MAX_ITEMS]
        items = []
        for index, article_id in enumerate(ordered, start=1):
            hop = 2 if any(row["article_id"] == article_id for row in hop2) else 1
            items.append(_item(self.retriever.bundle.clause(article_id), "S%d" % index, hop=hop))
        complete = status == "COMPLETE"
        partial, note = self._needs_partial_after_hop(
            question, [item["article_id"] for item in items], []
        )
        if not complete and not partial:
            complete = True
        if partial:
            result = {"mode": "group", "groups": [_group(items, "PARTIAL", missing_note=note)]}
        else:
            mode = "single" if len(items) == 1 else "group"
            result = {"mode": mode, "groups": [_group(items, "COMPLETE")]}
        total = hop1_ms + decide_ms + hop2_ms
        timings["hop2_retrieve"] = hop2_ms
        timings["total_to_cards"] = round(total, 3)
        return {
            "result": result,
            "model_calls": calls,
            "diagnostics": {
                "backend": self.decision_backend,
                "decision": decision,
                "hop1_top10": hop1_ids,
                "group_items": [c["article_id"] for c in top_items],
                "hop2_added": [row["article_id"] for row in hop2],
                "hop2_links": hop2_links if status == "NEED_HOP" else [],
            },
            "timings": timings,
        }

    def sag2_local_original(self, question: str) -> dict:
        candidates, hop1_ms = self._hop1(question)
        if not candidates:
            return {
                "result": _no_support("SAG2 无候选"),
                "model_calls": [],
                "diagnostics": {"backend": self.decision_backend, "hop1_top10": []},
                "timings": {"hop1_retrieve": hop1_ms, "total_to_cards": hop1_ms},
            }
        decision, calls, meta, decide_ms = self._decide(question, candidates, selection_limit=3)
        status = decision["status"]
        hop1_ids = [c["article_id"] for c in candidates]
        selected = decision.get("selected_ids") or [candidates[0]["article_id"]]
        timings = {"hop1_retrieve": hop1_ms, "hop1_decide": decide_ms}
        if status == "NO_SUPPORT":
            timings["total_to_cards"] = round(hop1_ms + decide_ms, 3)
            return {
                "result": _no_support("SAG2 原版决策无支持"),
                "model_calls": calls,
                "diagnostics": {
                    "backend": self.decision_backend,
                    "decision": decision,
                    "hop1_top10": hop1_ids,
                    "hop2_added": [],
                },
                "timings": timings,
            }
        if status == "PARTIAL":
            items = [_item(self.retriever.bundle.clause(selected[0]), "S1", hop=1)]
            timings["total_to_cards"] = round(hop1_ms + decide_ms, 3)
            return {
                "result": {
                    "mode": "group",
                    "groups": [_group(items, "PARTIAL", missing_note=decision.get("missing_aspect", ""))],
                },
                "model_calls": calls,
                "diagnostics": {
                    "backend": self.decision_backend,
                    "decision": decision,
                    "hop1_top10": hop1_ids,
                    "hop2_added": [],
                },
                "timings": timings,
            }
        hop2 = []
        hop2_ms = 0.0
        if status == "NEED_HOP":
            hop2, hop2_links, hop2_ms = self._expand_hop2(
                question,
                selected[:1],
                set(hop1_ids),
                decision.get("bridge_query", ""),
            )
            if not hop2:
                items = [_item(self.retriever.bundle.clause(selected[0]), "S1", hop=1)]
                timings["hop2_retrieve"] = hop2_ms
                timings["total_to_cards"] = round(hop1_ms + decide_ms + hop2_ms, 3)
                return {
                    "result": {
                        "mode": "group",
                        "groups": [_group(items, "PARTIAL", missing_note="二跳未找到库内补证条款")],
                    },
                    "model_calls": calls,
                    "diagnostics": {
                        "backend": self.decision_backend,
                        "decision": decision,
                        "hop1_top10": hop1_ids,
                        "hop2_links": hop2_links,
                        "hop2_added": [],
                    },
                    "timings": timings,
                }
        ordered = []
        for article_id in selected + [row["article_id"] for row in hop2]:
            if article_id not in ordered:
                ordered.append(article_id)
        ordered = ordered[: GROUP_MAX_ITEMS + HOP2_MAX_ITEMS]
        items = [
            _item(
                self.retriever.bundle.clause(article_id),
                "S%d" % index,
                2 if any(row["article_id"] == article_id for row in hop2) else 1,
            )
            for index, article_id in enumerate(ordered, start=1)
        ]
        partial, note = self._needs_partial_after_hop(
            question, [item["article_id"] for item in items], []
        )
        if partial:
            result = {"mode": "group", "groups": [_group(items, "PARTIAL", missing_note=note)]}
        else:
            mode = "single" if len(items) == 1 else "group"
            result = {"mode": mode, "groups": [_group(items, "COMPLETE")]}
        timings["hop2_retrieve"] = hop2_ms
        timings["total_to_cards"] = round(hop1_ms + decide_ms + hop2_ms, 3)
        return {
            "result": result,
            "model_calls": calls,
            "diagnostics": {
                "backend": self.decision_backend,
                "decision": decision,
                "hop1_top10": hop1_ids,
                "hop2_added": [row["article_id"] for row in hop2],
                "hop2_links": hop2_links if status == "NEED_HOP" else [],
            },
            "timings": timings,
        }

    def answer(self, pipeline: str, question: str) -> dict:
        if pipeline not in PIPELINES:
            raise ValueError("unknown pipeline: %s" % pipeline)
        started = time.perf_counter()
        output = getattr(self, pipeline)(question)
        output.setdefault("timings", {})
        output["timings"]["summary_total"] = 0
        output["timings"]["total_to_cards"] = output["timings"].get(
            "total_to_cards", round((time.perf_counter() - started) * 1000.0, 3)
        )
        output["result"]["query"] = question
        output["result"]["timings_ms"] = {
            key: int(round(value)) for key, value in output["timings"].items()
        }
        return output