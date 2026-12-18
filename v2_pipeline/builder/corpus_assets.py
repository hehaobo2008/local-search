import re
from dataclasses import dataclass, field
from pathlib import Path

from .hash_utils import read_json, sha256_file, sha256_text

CHAPTER_HEADING = re.compile(r"^第[一二三四五六七八九十百零0-9]+章[\s\u3000\xa0]*(.*)$")
CHAPTER_ID_NUMBER = re.compile(r"_ch(\d+)$")


@dataclass
class ArticleRecord:
    rowid: int
    article_id: str
    doc_id: str
    doc_title: str
    version_id: str
    article_no: str
    chapter: str
    text: str
    source_url: str
    sha256: str
    article_number: int
    chapter_id: str
    pdf_page_start: int = -1
    pdf_pages_all: list[int] = field(default_factory=list)
    scope_tag: str = ""
    defined_terms: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)


def parse_chapter_titles(document_text: str) -> list[str]:
    titles = []
    for line in document_text.splitlines():
        match = CHAPTER_HEADING.match(line.strip())
        if match:
            titles.append(line.strip())
    return titles


def chapter_order_key(chapter_id: str) -> int:
    match = CHAPTER_ID_NUMBER.search(chapter_id)
    return int(match.group(1)) if match else 0


def load_article_assets(articles_path: Path, documents_dir: Path, manifest_path: Path,
                        audit_report_path: Path | None = None) -> dict:
    manifest = read_json(manifest_path)
    manifest_docs = {item["doc_id"]: item for item in manifest["documents"]}
    doc_order = [item["doc_id"] for item in manifest["documents"]]

    source_lines = articles_path.read_text(encoding="utf-8").splitlines()
    raw_articles = [read_json_line(line) for line in source_lines if line.strip()]
    by_id = {}
    for item in raw_articles:
        article_id = item["article_id"]
        if article_id in by_id:
            raise ValueError(f"duplicate article_id: {article_id}")
        expected_hash = item.get("text_sha256")
        actual_hash = sha256_text(item["text"])
        if expected_hash != actual_hash:
            raise ValueError(f"text sha256 mismatch: {article_id}")
        by_id[article_id] = item

    doc_checks = []
    chapter_map = {}
    for doc_id in doc_order:
        doc_meta = manifest_docs[doc_id]
        document_path = documents_dir / doc_meta["file"].split("/")[-1]
        if not document_path.is_file():
            raise FileNotFoundError(f"document missing: {document_path}")
        actual_doc_hash = sha256_file(document_path)
        if actual_doc_hash != doc_meta["sha256"]:
            raise ValueError(f"document sha256 mismatch: {doc_id}")
        document_text = document_path.read_text(encoding="utf-8")
        titles = parse_chapter_titles(document_text)
        chapter_ids = sorted({item["chapter_id"] for item in raw_articles if item["doc_id"] == doc_id},
                             key=chapter_order_key)
        mapping = {}
        mapping_status = "heading_count_mismatch"
        if len(titles) == len(chapter_ids):
            mapping = {chapter_id: title for chapter_id, title in zip(chapter_ids, titles)}
            mapping_status = "mapped"
        chapter_map.update(mapping)
        doc_checks.append({
            "doc_id": doc_id,
            "document_path": str(document_path),
            "document_sha256": actual_doc_hash,
            "manifest_sha256": doc_meta["sha256"],
            "chapter_headings": len(titles),
            "chapter_ids": len(chapter_ids),
            "chapter_mapping": mapping_status,
        })

    articles = []
    for doc_id in doc_order:
        doc_meta = manifest_docs[doc_id]
        doc_articles = [item for item in raw_articles if item["doc_id"] == doc_id]
        doc_articles.sort(key=lambda item: (item["article_number"], item["article_id"]))
        seen_numbers = set()
        for item in doc_articles:
            if item["article_number"] in seen_numbers:
                raise ValueError(f"duplicate article_number in {doc_id}: {item['article_number']}")
            seen_numbers.add(item["article_number"])
            chapter_id = item["chapter_id"]
            chapter_title = chapter_map.get(chapter_id, "")
            chapter = f"{chapter_id} {chapter_title}".strip() if chapter_title else chapter_id
            articles.append(ArticleRecord(
                rowid=0,
                article_id=item["article_id"],
                doc_id=doc_id,
                doc_title=doc_meta["title"],
                version_id="snapshot:" + doc_meta["sha256"],
                article_no=item["article_label"],
                chapter=chapter,
                text=item["text"],
                source_url=item.get("source_url") or doc_meta.get("source_url", ""),
                sha256=item["text_sha256"],
                article_number=item["article_number"],
                chapter_id=chapter_id,
            ))
    articles.sort(key=lambda item: (doc_order.index(item.doc_id), item.article_number, item.article_id))
    for index, article in enumerate(articles, start=1):
        article.rowid = index

    counts = {
        "articles": len(articles),
        "documents": len({article.doc_id for article in articles}),
        "chapters": len({(article.doc_id, article.chapter_id) for article in articles}),
    }
    audit_checks = {}
    if audit_report_path is not None:
        audit = read_json(audit_report_path)
        audit_counts = {item["doc_id"]: item["article_count"] for item in audit["documents"]}
        for doc_id, count in audit_counts.items():
            actual = sum(1 for article in articles if article.doc_id == doc_id)
            if actual != count:
                raise ValueError(f"audit article_count mismatch: {doc_id} {actual} != {count}")
        audit_checks = {
            "audit_report_path": str(audit_report_path),
            "documents_checked": len(audit_counts),
            "matches": True,
        }

    return {
        "articles": articles,
        "counts": counts,
        "manifest": manifest,
        "manifest_path": str(manifest_path),
        "manifest_sha256": sha256_file(manifest_path),
        "articles_path": str(articles_path),
        "articles_sha256": sha256_file(articles_path),
        "doc_checks": doc_checks,
        "audit_checks": audit_checks,
    }


def read_json_line(line: str):
    import json
    return json.loads(line)


def load_reference_records(records_path: Path) -> list[dict]:
    import json
    records = []
    with open(records_path, "r", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                records.append(json.loads(line))
    return records