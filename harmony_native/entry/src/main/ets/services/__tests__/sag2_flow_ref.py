"""SAG2 控制流参考实现（与 ArkTS Sag2RetrievalFlow 同构），用于真实库读取与 Mock 六场景验收。
真实资产路径来自 common_paths；夹具 Reader 与真实 SqliteReader 共用同一流程。"""
import json
import math
import re
import sqlite3
import time

from token_flow_ref import tokenize, tokenize_to_fts_column

STATUSES = ("COMPLETE", "NEED_HOP", "PARTIAL", "NO_SUPPORT")
SOURCE_ID = re.compile(r"^S[1-9][0-9]?$")
DEFAULT_OPTIONS = {
    "hop1_top": 12, "hop2_top": 4, "decision_token_budget": 50,
    "max_hops": 2, "snippet_codepoints": 320,
}


class Reader:
    def article_count(self): raise NotImplementedError
    def article_id_of(self, rowid): raise NotImplementedError
    def rowid_of(self, article_id): raise NotImplementedError
    def vector_at(self, rowid): return None
    def clause_by_rowid(self, rowid): raise NotImplementedError
    def fts_exact(self, terms): raise NotImplementedError
    def fts_ranked(self, terms, limit): raise NotImplementedError
    def query_terms(self, query): return tokenize(query)
    def links_from(self, article_id): return []


class FixtureReader(Reader):
    """内存夹具：词流用冻结 tokenize_to_fts_column，BM25 用与端侧一致的公式。"""

    def __init__(self, clauses, links=None, vectors=None):
        self.clauses = {int(c["rowid"]): dict(c) for c in clauses}
        self.order = sorted(self.clauses)
        self.links = links or []
        self.vectors = vectors or {}
        self.tokens = {}
        self.lengths = {}
        self.df = {}
        for rowid, clause in self.clauses.items():
            toks = tokenize_to_fts_column(clause.get("text", "")).split(" ") if clause.get("text") else []
            toks = [t for t in toks if t]
            self.tokens[rowid] = toks
            self.lengths[rowid] = len(toks)
            for term in set(toks):
                self.df[term] = self.df.get(term, 0) + 1
        self.n = len(self.clauses)
        self.avg = max(1.0, sum(self.lengths.values()) / max(1, self.n))

    def article_count(self):
        return self.n

    def article_id_of(self, rowid):
        clause = self.clauses.get(rowid)
        return clause["article_id"] if clause else None

    def rowid_of(self, article_id):
        for rowid, clause in self.clauses.items():
            if clause["article_id"] == article_id:
                return rowid
        return None

    def vector_at(self, rowid):
        return self.vectors.get(rowid)

    def clause_by_rowid(self, rowid):
        return self.clauses.get(rowid)

    def fts_exact(self, terms):
        query = [t for t in terms if t]
        if not query:
            return []
        return [rowid for rowid in self.order if all(t in self.tokens[rowid] for t in query)]

    def fts_ranked(self, terms, limit):
        query = set(t for t in terms if t)
        scored = []
        for rowid in self.order:
            tf_map = {}
            for term in self.tokens[rowid]:
                tf_map[term] = tf_map.get(term, 0) + 1
            score = 0.0
            for term in query:
                tf = tf_map.get(term, 0)
                if tf <= 0:
                    continue
                df = self.df.get(term, 0)
                idf = math.log(1 + (self.n - df + 0.5) / (df + 0.5))
                score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * self.lengths[rowid] / self.avg))
            if score > 0:
                scored.append((rowid, score))
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:limit]

    def links_from(self, article_id):
        return [dict(link) for link in self.links if link["from_id"] == article_id]


class SqliteReader(Reader):
    """真实只读库：FTS5 参数化 MATCH + bm25() 排序。"""

    def __init__(self, db_path):
        self.conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        self.conn.row_factory = sqlite3.Row
        self.ids = {}
        self.by_article = {}
        for row in self.conn.execute("SELECT rowid, article_id FROM clauses ORDER BY rowid"):
            self.ids[row["rowid"]] = row["article_id"]
            self.by_article[row["article_id"]] = row["rowid"]

    def article_count(self):
        return len(self.ids)

    def article_id_of(self, rowid):
        return self.ids.get(rowid)

    def rowid_of(self, article_id):
        return self.by_article.get(article_id)

    def clause_by_rowid(self, rowid):
        row = self.conn.execute(
            "SELECT rowid, article_id, doc_id, doc_title, version_id, article_no, chapter, text, "
            "pdf_page_start, pdf_pages_all_json, source_url, sha256, scope_tag, defined_terms_json, actions_json "
            "FROM clauses WHERE rowid = ?", (rowid,)).fetchone()
        if row is None:
            return None
        return {
            "rowid": row["rowid"], "article_id": row["article_id"], "doc_id": row["doc_id"],
            "doc_title": row["doc_title"], "version_id": row["version_id"], "article_no": row["article_no"],
            "chapter": row["chapter"], "text": row["text"], "pdf_page_start": row["pdf_page_start"],
            "pdf_pages_all": json.loads(row["pdf_pages_all_json"]), "source_url": row["source_url"],
            "sha256": row["sha256"], "scope_tag": row["scope_tag"],
            "defined_terms": json.loads(row["defined_terms_json"]), "actions": json.loads(row["actions_json"]),
        }

    def fts_exact(self, terms):
        query = [t for t in terms if t]
        if not query:
            return []
        expr = " ".join('"' + term.replace('"', '""') + '"' for term in query)
        rows = self.conn.execute(
            "SELECT rowid FROM clauses_fts WHERE tokens MATCH ? ORDER BY rowid", (expr,)).fetchall()
        return [row[0] for row in rows]

    def fts_ranked(self, terms, limit):
        seen = []
        for term in terms:
            if term and term not in seen:
                seen.append(term)
        if not seen:
            return []
        expr = " OR ".join('"' + term.replace('"', '""') + '"' for term in seen)
        rows = self.conn.execute(
            "SELECT rowid, bm25(clauses_fts) AS score FROM clauses_fts WHERE tokens MATCH ? "
            "ORDER BY score ASC LIMIT ?", (expr, limit)).fetchall()
        return [(row[0], row[1]) for row in rows]

    def links_from(self, article_id):
        rows = self.conn.execute(
            "SELECT from_id, to_id, link_type, bridge_term, df_count FROM clause_links WHERE from_id = ?",
            (article_id,)).fetchall()
        return [dict(row) for row in rows]

    def close(self):
        self.conn.close()


def rrf_fuse(lexical, dense, k=60, top=12, lexical_weight=1.0, dense_weight=1.0):
    lex_rank = {x: i + 1 for i, x in enumerate(lexical)}
    dense_rank = {x: i + 1 for i, x in enumerate(dense)}
    ids = list(dict.fromkeys(list(lexical) + list(dense)))
    entries = []
    for ident in ids:
        lr = lex_rank.get(ident, -1)
        dr = dense_rank.get(ident, -1)
        score = 0.0
        if lr > 0:
            score += lexical_weight / (k + lr)
        if dr > 0:
            score += dense_weight / (k + dr)
        entries.append({"id": ident, "score": score, "lexicalRank": lr, "denseRank": dr})
    entries.sort(key=lambda e: (-e["score"], e["id"]))
    return entries[:top]


def parse_decision(raw):
    try:
        view = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(view, dict):
        return None
    status = view.get("status", "")
    if status not in STATUSES:
        return None
    selected = view.get("selected_ids", [])
    if not isinstance(selected, list):
        return None
    roles = view.get("roles", {}) or {}
    if not isinstance(roles, dict):
        return None
    return {
        "status": status, "selected_ids": selected, "roles": roles,
        "bridge_query": view.get("bridge_query", "") or "",
        "missing_aspect": view.get("missing_aspect", "") or "",
    }


def validate_decision(decision, ctx):
    if ctx["truncated"]:
        return False, "truncated_output"
    if decision["status"] not in STATUSES:
        return False, "bad_status"
    if ctx["token_count"] > ctx["token_budget"]:
        return False, "token_budget"
    if ctx["hop"] > ctx["max_hops"]:
        return False, "hop_budget"
    authorized = set(ctx["authorized_ids"])
    seen = set()
    for ident in decision["selected_ids"]:
        if not SOURCE_ID.match(ident):
            return False, "id_format"
        if ident not in authorized:
            return False, "id_not_authorized"
        if ident in seen:
            return False, "duplicate_id"
        seen.add(ident)
    for key in decision["roles"].keys():
        if key not in seen:
            return False, "role_key_not_selected"
    if decision["status"] == "NO_SUPPORT" and decision["selected_ids"]:
        return False, "no_support_has_candidates"
    if decision["status"] == "NEED_HOP" and not decision["bridge_query"].strip():
        return False, "need_hop_missing_bridge"
    if decision["status"] == "PARTIAL":
        if not decision["missing_aspect"].strip():
            return False, "partial_missing_aspect"
        if not decision["selected_ids"]:
            return False, "partial_without_selection"
    if decision["status"] == "COMPLETE" and not decision["selected_ids"]:
        return False, "complete_without_selection"
    meta = {m["sourceId"]: (m["docId"], m["versionId"]) for m in ctx["candidates"]}
    versions = {}
    for ident in decision["selected_ids"]:
        if ident in meta:
            doc_id, version = meta[ident]
            versions.setdefault(doc_id, set()).add(version)
    if any(len(vs) > 1 for vs in versions.values()):
        return False, "version_conflict"
    return True, ""


def _add_candidate(pool, by_source, used, rowid, hop):
    if rowid in used:
        return
    used.add(rowid)
    source_id = "S" + str(len(pool) + 1)
    entry = {"sourceId": source_id, "rowid": rowid, "hop": hop}
    pool.append(entry)
    by_source[source_id] = entry


def _retrieve_hop1(reader, embedder, query, opt):
    terms = reader.query_terms(query)
    lexical = [str(rowid) for rowid, _score in reader.fts_ranked(terms, 60)]
    dense = []
    if embedder is not None:
        qv = embedder(query)
        if qv is not None and len(qv) == 512:
            scored = []
            for rowid in range(1, reader.article_count() + 1):
                vec = reader.vector_at(rowid)
                if vec is None:
                    continue
                dot = sum(qv[i] * vec[i] for i in range(512))
                if dot > 0:
                    scored.append((rowid, dot))
            scored.sort(key=lambda item: (-item[1], item[0]))
            dense = [str(rowid) for rowid, _score in scored]
    fused = rrf_fuse(lexical, dense, 60, opt["hop1_top"])
    return [int(entry["id"]) for entry in fused]


def _retrieve_hop2(reader, bridge_query, pool, used, opt):
    order = []
    seen = set()
    for rowid, _score in reader.fts_ranked(reader.query_terms(bridge_query), 40):
        if rowid not in used and rowid not in seen:
            seen.add(rowid)
            order.append(rowid)
        if len(order) >= opt["hop2_top"]:
            break
    for entry in pool:
        if len(order) >= opt["hop2_top"]:
            break
        article_id = reader.article_id_of(entry["rowid"])
        if article_id is None:
            continue
        for link in reader.links_from(article_id):
            if len(order) >= opt["hop2_top"]:
                break
            rowid = reader.rowid_of(link["to_id"])
            if rowid is not None and rowid not in used and rowid not in seen:
                seen.add(rowid)
                order.append(rowid)
    return order


def _decide(reader, decide_fn, stage, query, bridge_query, pool, hop, opt):
    raw, truncated, token_count = decide_fn(stage, query, bridge_query, pool, hop)
    parsed = parse_decision(raw)
    if parsed is None:
        return {"ok": False, "code": "malformed_decision", "decision": None}
    meta = []
    for entry in pool:
        clause = reader.clause_by_rowid(entry["rowid"])
        if clause is None:
            continue
        meta.append({"sourceId": entry["sourceId"], "docId": clause["doc_id"],
                     "versionId": clause["version_id"], "scopeTag": clause["scope_tag"]})
    ctx = {
        "authorized_ids": [entry["sourceId"] for entry in pool], "candidates": meta, "hop": hop,
        "max_hops": opt["max_hops"], "token_count": token_count,
        "token_budget": opt["decision_token_budget"], "truncated": truncated,
    }
    ok, code = validate_decision(parsed, ctx)
    if not ok:
        return {"ok": False, "code": code, "decision": None}
    return {"ok": True, "code": "", "decision": parsed}


def _snippet(text, limit):
    return text if len(text) <= limit else text[:limit]


def _summary(status, text, cited):
    return {"status": status, "text": text, "cited_ids": cited}


def _build_result(query, decision, pool, by_source, reader, opt):
    groups_map = {}
    order = []
    for source_id in decision["selected_ids"]:
        entry = by_source.get(source_id)
        if entry is None:
            continue
        clause = reader.clause_by_rowid(entry["rowid"])
        if clause is None:
            continue
        key = clause["doc_id"] + "|" + clause["version_id"] + "|" + clause["scope_tag"]
        snippet = _snippet(clause["text"], opt["snippet_codepoints"])
        role = decision["roles"].get(source_id, "证据")
        item = {
            "source_id": source_id, "role_tag": role, "article_id": clause["article_id"],
            "doc_id": clause["doc_id"], "doc_title": clause["doc_title"], "version_id": clause["version_id"],
            "article_no": clause["article_no"], "snippet": snippet, "full_text": clause["text"],
            "hop": entry["hop"], "chapter": clause["chapter"], "pdf_page_start": clause["pdf_page_start"],
            "source_url": clause["source_url"], "truncated": len(snippet) < len(clause["text"]),
        }
        if key not in groups_map:
            groups_map[key] = []
            order.append(key)
        groups_map[key].append(item)
    groups = []
    for index, key in enumerate(order, start=1):
        items = groups_map[key]
        completeness = "PARTIAL" if decision["status"] == "PARTIAL" else "COMPLETE"
        group = {
            "group_id": "G" + str(index),
            "scenario_label": items[0]["doc_title"] + " · " + items[0]["version_id"] + " · " + items[0]["article_no"],
            "completeness": completeness, "items": items, "summary": _summary("idle", "", []),
        }
        if completeness == "PARTIAL":
            group["missing_note"] = decision["missing_aspect"]
        groups.append(group)
    mode = "no_support"
    if len(groups) == 1 and len(groups[0]["items"]) == 1 and groups[0]["completeness"] == "COMPLETE":
        mode = "single"
    elif len(groups) >= 1:
        mode = "group"
    return {"mode": mode, "query": query, "groups": groups, "timings_ms": {}}


def _empty(query, mode, timings, notice):
    result = {"mode": mode, "query": query, "groups": [], "timings_ms": timings}
    if notice:
        result["notice"] = notice
    return result


def run_flow(reader, embedder, decide_fn, query, options=None):
    opt = dict(DEFAULT_OPTIONS)
    if options:
        opt.update(options)
    timings = {}
    pool, by_source, used = [], {}, set()

    started = time.time()
    hop1 = _retrieve_hop1(reader, embedder, query, opt)
    timings["hop1_retrieve"] = int((time.time() - started) * 1000)
    for rowid in hop1:
        _add_candidate(pool, by_source, used, rowid, 1)

    initial = _decide(reader, decide_fn, "initial", query, "", pool, 1, opt)
    timings["hop1_decide"] = 0
    if not initial["ok"]:
        return _empty(query, "no_support", timings, "initial_decision_rejected:" + initial["code"])
    if initial["decision"]["status"] == "NO_SUPPORT":
        return _empty(query, "no_support", timings, "")

    hop = 1
    bridge_query = initial["decision"]["bridge_query"]
    if initial["decision"]["status"] == "NEED_HOP" and opt["max_hops"] >= 2:
        started = time.time()
        for rowid in _retrieve_hop2(reader, bridge_query, pool, used, opt):
            _add_candidate(pool, by_source, used, rowid, 2)
        timings["hop2_retrieve"] = int((time.time() - started) * 1000)
        hop = 2

    joint = _decide(reader, decide_fn, "joint", query, bridge_query, pool, hop, opt)
    timings["hop2_decide"] = 0
    if not joint["ok"]:
        return _empty(query, "no_support", timings, "joint_decision_rejected:" + joint["code"])

    result = _build_result(query, joint["decision"], pool, by_source, reader, opt)
    result["timings_ms"] = timings
    timings["total_to_cards"] = int((time.time() - started) * 1000)
    return result