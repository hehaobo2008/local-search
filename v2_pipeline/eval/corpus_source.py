"""只读加载并校验 LS v2 双文档语料，构建契约对齐的条款/边/切分产物。

资产来源（只读，允许范围的本地存量）：
  work/local_search_20261109
  real_search/data/corpus.json

该文件含 rail_quality(75) + construction_quality(82) 共 157 条锁定版本的
完整规范文本，文件字节 SHA-256 与 manifest 的 corpus_sha256 一致：
  5fbd49cb02409b6f9e8486e149688b7c87292a483186161825253e8e73d88a84

本模块只读取上述文件与仓库内只读 corpus/relations.jsonl，不修改任何只读资产。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .contract import (
    ARTICLE_RE,
    ContractError,
    cn_number_to_int,
    sha256_canonical,
    sha256_file,
    sha256_text,
    tokenize,
)

DEFAULT_ASSET_ROOT = (
    str(Path(__file__).resolve().parents[2] / "work" / "local_search_20261109")
)
CORPUS_RELATIVE = os.path.join("real_search", "data", "corpus.json")
EXPECTED_CORPUS_FILE_SHA256 = (
    "5fbd49cb02409b6f9e8486e149688b7c87292a483186161825253e8e73d88a84"
)
EXPECTED_CANONICAL_ARTICLES_SHA256 = (
    "4a13a271e5249529e53d680e1644eb633c33fecd1b5a89537460706fe098fc39"
)
EXPECTED_ARTICLE_COUNT = 157
EXPECTED_VERSION_PINS = {
    "rail_quality": "amended_2021_12_23",
    "construction_quality": "revised_2019_04_23",
}

REPO_ROOT = Path(__file__).resolve().parents[2]
RELATIONS_PATH = REPO_ROOT / "corpus" / "relations.jsonl"

SPLIT_SPEC = {
    "rail_quality": {"eval_chapters": [2, 3, 4, 6, 8]},
    "construction_quality": {"eval_chapters": [2, 3, 4, 8]},
}

BRIDGE_TERM_ALLOWLIST = [
    "试块",
    "试件",
    "见证取样",
    "现场取样",
    "取样",
    "送检",
    "检测机构",
    "质量检测机构",
    "技术交底",
    "专项技术交底",
    "隐蔽工程",
    "签认",
    "签字",
    "书面记录",
    "进场试验",
    "竣工验收",
    "备案",
    "运营安全评估",
    "资质等级",
    "超越",
    "转包",
    "违法分包",
    "监理单位",
    "建设单位",
    "施工单位",
    "质量管理机构",
    "专职质量管理人员",
    "质量责任制",
    "工程质量事故",
    "事故报告",
    "保修期",
    "监督手续",
    "施工图审查",
    "强制性标准",
]


def asset_root(explicit: str | None = None) -> Path:
    root = explicit or os.environ.get("SAG2_ASSET_ROOT") or DEFAULT_ASSET_ROOT
    return Path(root)


class CorpusBundle:
    def __init__(self, meta: dict, clauses: list[dict]):
        self.meta = meta
        self.clauses = clauses
        self.by_id = {clause["article_id"]: clause for clause in clauses}
        self.by_rowid = {clause["rowid"]: clause for clause in clauses}
        self.chapter_order = _chapter_order(clauses)
        self.split = _assign_splits(clauses, self.chapter_order)

    def clause(self, article_id: str) -> dict:
        if article_id not in self.by_id:
            raise ContractError("unknown article_id: %s" % article_id)
        return self.by_id[article_id]

    def split_of(self, article_id: str) -> str:
        return self.split[self.clause(article_id)["chapter_key"]]

    def ids_by_split(self, split: str) -> list[str]:
        return [
            clause["article_id"]
            for clause in self.clauses
            if self.split[clause["chapter_key"]] == split
        ]


def _parse_chapter_ordinal(chapter: str) -> int:
    match = re.match(r"^第([一二三四五六七八九十百零]+)章", chapter)
    if not match:
        raise ContractError("unparseable chapter: %r" % chapter)
    return cn_number_to_int(match.group(1))


def _chapter_key(clause: dict) -> str:
    return "%s|%s" % (clause["doc_id"], clause["chapter"])


def _chapter_order(clauses: list[dict]) -> dict:
    order: dict[str, int] = {}
    for clause in clauses:
        key = _chapter_key(clause)
        if key not in order:
            order[key] = _parse_chapter_ordinal(clause["chapter"])
    return order


def _assign_splits(clauses: list[dict], chapter_order: dict) -> dict:
    mapping: dict[str, str] = {}
    for clause in clauses:
        key = _chapter_key(clause)
        eval_chapters = SPLIT_SPEC[clause["doc_id"]]["eval_chapters"]
        ordinal = chapter_order[key]
        mapping[key] = "eval" if ordinal in eval_chapters else "pool"
    for docs in SPLIT_SPEC.values():
        for ordinal in docs["eval_chapters"]:
            if not any(abs(value - ordinal) == 0 for value in chapter_order.values()):
                raise ContractError("eval chapter ordinal %d not observed" % ordinal)
    return mapping


def load_verified_corpus(explicit_root: str | None = None) -> CorpusBundle:
    path = asset_root(explicit_root) / CORPUS_RELATIVE
    if not path.exists():
        raise ContractError("corpus asset missing: %s" % path)
    file_sha = sha256_file(path)
    if file_sha != EXPECTED_CORPUS_FILE_SHA256:
        raise ContractError(
            "corpus file sha256 mismatch: %s != %s"
            % (file_sha, EXPECTED_CORPUS_FILE_SHA256)
        )
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
    articles = payload.get("articles")
    if not isinstance(articles, list):
        raise ContractError("corpus.articles missing")
    if len(articles) != EXPECTED_ARTICLE_COUNT:
        raise ContractError("article count %d != %d" % (len(articles), EXPECTED_ARTICLE_COUNT))
    canonical_sha = sha256_canonical(articles)
    if canonical_sha != EXPECTED_CANONICAL_ARTICLES_SHA256:
        raise ContractError(
            "canonical articles sha256 mismatch: %s != %s"
            % (canonical_sha, EXPECTED_CANONICAL_ARTICLES_SHA256)
        )

    clauses: list[dict] = []
    seen_ids: set[str] = set()
    for rowid, article in enumerate(articles, start=1):
        article_id = article["article_id"]
        if article_id in seen_ids:
            raise ContractError("duplicate article_id: %s" % article_id)
        seen_ids.add(article_id)
        doc_id = article["doc_id"]
        if doc_id not in EXPECTED_VERSION_PINS:
            raise ContractError("unexpected doc_id: %s" % doc_id)
        if article["version_id"] != EXPECTED_VERSION_PINS[doc_id]:
            raise ContractError(
                "version mismatch for %s: %s" % (article_id, article["version_id"])
            )
        text = article["text"]
        if not isinstance(text, str) or not text.strip():
            raise ContractError("empty text: %s" % article_id)
        if sha256_text(text) != article.get("sha256"):
            raise ContractError("text sha256 mismatch: %s" % article_id)
        match = ARTICLE_RE.match(article["article_no"] + " ")
        if not match:
            raise ContractError("unparseable article_no: %s" % article["article_no"])
        clause = {
            "rowid": rowid,
            "article_id": article_id,
            "doc_id": doc_id,
            "doc_title": article.get("doc_title", ""),
            "version_id": article["version_id"],
            "article_no": article["article_no"],
            "article_num": cn_number_to_int(match.group(1)),
            "chapter": article.get("chapter", ""),
            "chapter_key": "%s|%s" % (doc_id, article.get("chapter", "")),
            "text": text,
            "pdf_page_start": int(article.get("pdf_page_start", -1)),
            "pdf_pages_all_json": json.dumps(
                article.get("pdf_pages_all", []), ensure_ascii=False
            ),
            "source_url": article.get("source_url", ""),
            "sha256": article["sha256"],
            "scope_tag": "",
            "defined_terms_json": "[]",
            "actions_json": "[]",
            "anchor": article.get("anchor", ""),
            "token_count": len(tokenize(text)),
        }
        clauses.append(clause)

    for doc_id, version_id in EXPECTED_VERSION_PINS.items():
        doc_ids = [c["article_id"] for c in clauses if c["doc_id"] == doc_id]
        expected = 75 if doc_id == "rail_quality" else 82
        if len(doc_ids) != expected:
            raise ContractError("%s count %d != %d" % (doc_id, len(doc_ids), expected))

    meta = {
        "source_path": str(path),
        "source_file_sha256": file_sha,
        "corpus_sha256": canonical_sha,
        "source_manifest_sha256": payload.get("source_sha256", ""),
        "manifest_corpus_sha256": payload.get("docs_manifest_sha256", ""),
        "version_pins": EXPECTED_VERSION_PINS,
        "article_count": len(clauses),
        "per_document": {
            doc_id: sum(1 for c in clauses if c["doc_id"] == doc_id)
            for doc_id in EXPECTED_VERSION_PINS
        },
        "rowid_continuous": [c["rowid"] for c in clauses] == list(range(1, len(clauses) + 1)),
    }
    return CorpusBundle(meta, clauses)


def load_relations(path: Path | None = None) -> list[dict]:
    relations_path = path or RELATIONS_PATH
    if not relations_path.exists():
        return []
    rows = []
    with open(relations_path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _neighbor_links(clauses: list[dict]) -> list[dict]:
    buckets: dict[tuple, list[dict]] = {}
    for clause in clauses:
        key = (clause["doc_id"], clause["version_id"], clause["chapter"])
        buckets.setdefault(key, []).append(clause)
    links: list[dict] = []
    for key in sorted(buckets):
        group = sorted(buckets[key], key=lambda c: c["article_num"])
        for left, right in zip(group, group[1:]):
            links.append(
                {
                    "from_id": left["article_id"],
                    "to_id": right["article_id"],
                    "link_type": "neighbor",
                    "bridge_term": "",
                    "df_count": 0,
                }
            )
            links.append(
                {
                    "from_id": right["article_id"],
                    "to_id": left["article_id"],
                    "link_type": "neighbor",
                    "bridge_term": "",
                    "df_count": 0,
                }
            )
    return links


def _reference_links(bundle: CorpusBundle, relations: list[dict]) -> list[dict]:
    links: list[dict] = []
    for relation in relations:
        if relation.get("relation_type") not in ("explicit_article", "amendment"):
            continue
        target = relation.get("target") or {}
        target_id = target.get("article_id")
        if not target_id or target_id not in bundle.by_id:
            continue
        source = (relation.get("source") or {}).get("article_id")
        if not source or source not in bundle.by_id:
            continue
        links.append(
            {
                "from_id": source,
                "to_id": target_id,
                "link_type": "reference",
                "bridge_term": "",
                "df_count": 0,
            }
        )
    return links


def term_document_frequency(bundle: CorpusBundle) -> dict[str, int]:
    df: dict[str, int] = {}
    for term in BRIDGE_TERM_ALLOWLIST:
        count = sum(1 for clause in bundle.clauses if term in clause["text"])
        if count:
            df[term] = count
    return df


def _term_bridge_links(bundle: CorpusBundle, df: dict[str, int]) -> list[dict]:
    links: list[dict] = []
    for term, count in sorted(df.items()):
        if not (2 <= count <= 3):
            continue
        holders = [c for c in bundle.clauses if term in c["text"]]
        for left in holders:
            for right in holders:
                if left["article_id"] >= right["article_id"]:
                    continue
                pair = [
                    {
                        "from_id": left["article_id"],
                        "to_id": right["article_id"],
                        "link_type": "term_bridge",
                        "bridge_term": term,
                        "df_count": count,
                    },
                    {
                        "from_id": right["article_id"],
                        "to_id": left["article_id"],
                        "link_type": "term_bridge",
                        "bridge_term": term,
                        "df_count": count,
                    },
                ]
                for link in pair:
                    if link["from_id"] != link["to_id"]:
                        links.append(link)
    return links


def build_clause_links(bundle: CorpusBundle, relations: list[dict] | None = None) -> list[dict]:
    relations = relations if relations is not None else load_relations()
    df = term_document_frequency(bundle)
    links = _neighbor_links(bundle.clauses)
    links.extend(_reference_links(bundle, relations))
    links.extend(_term_bridge_links(bundle, df))
    deduped: list[dict] = []
    seen: set[tuple] = set()
    for link in links:
        key = (link["from_id"], link["to_id"], link["link_type"], link["bridge_term"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(link)
    for index, link in enumerate(deduped, start=1):
        link["id"] = index
    return deduped, df


def build_external_references(relations: list[dict]) -> dict:
    """外部文档/旧版本引用索引：仅用于诚实缺证判定，不生成可检索边。"""
    refs: dict[str, list[dict]] = {}
    for relation in relations:
        if relation.get("relation_type") != "explicit_document":
            continue
        if relation.get("target_kind") != "external_document":
            continue
        source = (relation.get("source") or {}).get("article_id")
        if not source:
            continue
        refs.setdefault(source, []).append(
            {
                "relation_id": relation.get("relation_id"),
                "label": relation.get("evidence_text", ""),
                "note": relation.get("note", ""),
            }
        )
    return refs


def split_manifest(bundle: CorpusBundle) -> dict:
    chapters: dict[str, dict] = {}
    for clause in bundle.clauses:
        key = _chapter_key(clause)
        chapters[key] = {
            "doc_id": clause["doc_id"],
            "chapter": clause["chapter"],
            "ordinal": bundle.chapter_order[key],
            "split": bundle.split[key],
            "article_count": sum(
                1 for c in bundle.clauses if _chapter_key(c) == key
            ),
        }
    eval_ids = bundle.ids_by_split("eval")
    pool_ids = bundle.ids_by_split("pool")
    if set(eval_ids) & set(pool_ids):
        raise ContractError("eval/pool overlap")
    return {
        "schema_version": "sag2-eval-split-1",
        "spec": SPLIT_SPEC,
        "chapters": [chapters[key] for key in sorted(chapters)],
        "eval_article_count": len(eval_ids),
        "pool_article_count": len(pool_ids),
        "eval_article_ids": eval_ids,
        "pool_article_ids": pool_ids,
        "physical": "chapter-level assignment; no chapter appears in both splits",
    }


def write_corpus_artifacts(out_dir: str | Path, explicit_root: str | None = None) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    bundle = load_verified_corpus(explicit_root)
    relations = load_relations()
    links, df = build_clause_links(bundle, relations)
    external_refs = build_external_references(relations)
    splits = split_manifest(bundle)

    clauses_path = out / "clauses.jsonl"
    with open(clauses_path, "w", encoding="utf-8") as handle:
        for clause in bundle.clauses:
            handle.write(json.dumps(clause, ensure_ascii=False, sort_keys=True) + "\n")
    links_path = out / "links.jsonl"
    with open(links_path, "w", encoding="utf-8") as handle:
        for link in links:
            handle.write(json.dumps(link, ensure_ascii=False, sort_keys=True) + "\n")
    split_path = out / "split_manifest.json"
    with open(split_path, "w", encoding="utf-8") as handle:
        json.dump(splits, handle, ensure_ascii=False, indent=2)
    external_path = out / "external_refs.json"
    with open(external_path, "w", encoding="utf-8") as handle:
        json.dump(external_refs, handle, ensure_ascii=False, indent=2)

    link_type_counts: dict[str, int] = {}
    for link in links:
        link_type_counts[link["link_type"]] = link_type_counts.get(link["link_type"], 0) + 1
    fingerprint = {
        "schema_version": "sag2-eval-corpus-1",
        "corpus": bundle.meta,
        "clause_count": len(bundle.clauses),
        "link_count": len(links),
        "link_type_counts": link_type_counts,
        "term_bridge_df": df,
        "artifact_sha256": {
            "clauses.jsonl": sha256_file(clauses_path),
            "links.jsonl": sha256_file(links_path),
            "split_manifest.json": sha256_file(split_path),
            "external_refs.json": sha256_file(external_path),
        },
    }
    fingerprint_path = out / "corpus_fingerprint.json"
    with open(fingerprint_path, "w", encoding="utf-8") as handle:
        json.dump(fingerprint, handle, ensure_ascii=False, indent=2)
    return {
        "bundle": bundle,
        "links": links,
        "term_df": df,
        "external_refs": external_refs,
        "split_manifest": splits,
        "fingerprint": fingerprint,
        "paths": {
            "clauses": str(clauses_path),
            "links": str(links_path),
            "split": str(split_path),
            "external_refs": str(external_path),
            "fingerprint": str(fingerprint_path),
        },
    }