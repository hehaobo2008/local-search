from .fts_query import canonical_article_label, extract_article_references, strip_leading_article_label
from .token_flow import canonical_article_token

NEIGHBOR = "neighbor"
REFERENCE = "reference"
TERM_BRIDGE = "term_bridge"


def build_neighbor_links(articles) -> list[dict]:
    groups = {}
    for article in articles:
        groups.setdefault((article.doc_id, article.version_id, article.chapter), []).append(article)
    links = []
    for group in groups.values():
        group.sort(key=lambda item: (item.article_number, item.article_id))
        for left, right in zip(group, group[1:]):
            links.append(link(left.article_id, right.article_id, NEIGHBOR))
            links.append(link(right.article_id, left.article_id, NEIGHBOR))
    return dedupe_links(links)


def build_reference_links(articles) -> list[dict]:
    by_label = {}
    for article in articles:
        key = (article.doc_id, article.version_id, canonical_article_token(article.article_no))
        by_label[key] = article
    links = []
    for article in articles:
        body = strip_leading_article_label(article.text)
        for reference in extract_article_references(body):
            if not reference.endswith("条"):
                continue
            target = by_label.get((article.doc_id, article.version_id, reference))
            if target is None or target.article_id == article.article_id:
                continue
            links.append(link(article.article_id, target.article_id, REFERENCE))
    return dedupe_links(links)


def normalized_scope_value(value: str) -> str:
    return (value or "").strip()


def usable_bridge_term(term: str) -> bool:
    if len(term) < 2 or len(term) > 64:
        return False
    if term.isdigit() or all(char.isdigit() or char == "." for char in term):
        return False
    if any(char.isspace() for char in term):
        return False
    return True


def same_document_different_version(source, target) -> bool:
    return source.doc_id == target.doc_id and source.version_id != target.version_id


def build_term_bridge_links(articles, min_df: int = 2, max_df: int = 5) -> list[dict]:
    article_by_id = {article.article_id: article for article in articles}
    all_ids = [article.article_id for article in articles]
    text_by_id = {article.article_id: article.text for article in articles}
    scope_by_id = {article.article_id: normalized_scope_value(article.scope_tag) for article in articles}
    sources_by_term = {}
    for article in articles:
        for raw_term in article.defined_terms:
            term = normalized_scope_value(raw_term)
            if not usable_bridge_term(term):
                continue
            sources_by_term.setdefault(term, set()).add(article.article_id)
    links = []
    for term, source_ids in sources_by_term.items():
        targets = [article_id for article_id in all_ids if scope_by_id[article_id] == term]
        if not targets:
            continue
        df_count = sum(1 for article_id in all_ids if term in text_by_id[article_id])
        if df_count < min_df or df_count > max_df:
            continue
        for source_id in sorted(source_ids):
            for target_id in targets:
                if target_id == source_id:
                    continue
                if same_document_different_version(article_by_id[source_id], article_by_id[target_id]):
                    continue
                links.append(link(source_id, target_id, TERM_BRIDGE, bridge_term=term, df_count=df_count))
    return dedupe_links(links)


def link(from_id: str, to_id: str, link_type: str, bridge_term: str = "", df_count: int = 0) -> dict:
    return {
        "from_id": from_id,
        "to_id": to_id,
        "link_type": link_type,
        "bridge_term": bridge_term,
        "df_count": df_count,
    }


def dedupe_links(links: list[dict]) -> list[dict]:
    seen = set()
    result = []
    for item in links:
        key = (item["from_id"], item["to_id"], item["link_type"], item["bridge_term"])
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def link_counts(links: list[dict]) -> dict:
    counts = {NEIGHBOR: 0, REFERENCE: 0, TERM_BRIDGE: 0}
    for item in links:
        counts[item["link_type"]] += 1
    return counts