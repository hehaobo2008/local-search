"""Count original MuSiQue paragraphs that survive retrieval and enter the first answer group."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

from ...builder.hash_utils import sha256_file
from ..catalog import Catalog
from .doc2bot_recall import _normalized


_PARAGRAPH = re.compile(r" · ([1-9]\d*)$")
_EXCLUDED = {"heading", "optical", "page_header", "page_footer"}


def paragraph_ids(authorizations, catalog, expected):
    found = set()
    for aid, quotes in authorizations:
        row = catalog.get(aid)
        if row is None:
            raise ValueError("A saved article ID could not be resolved")
        if row.get("kind") in _EXCLUDED:
            continue
        marker = _PARAGRAPH.search(row["chapter"])
        if marker is None:
            continue
        node_id = str(int(marker.group(1)) - 1)
        source = expected.get(node_id)
        if source is not None and any(
                (clean := _normalized(quote)) and clean in source for quote in (quotes or [row["text"]])):
            found.add(node_id)
    return found


def _item_quotes(item):
    return [span["quote"] for span in item.get("segments", [])] or [item["snippet"]]


def measure(answers, gold, catalog):
    by_id = {row["id"]: row for row in gold}
    if len(answers) != len(by_id) or {record["id"] for record in answers} != set(by_id):
        raise ValueError("Answer IDs did not match the frozen MuSiQue questionnaire")

    results = []
    for record in answers:
        answer = record["answer"]
        expected = by_id[record["id"]]
        required = {node["id"]: _normalized(node["text"]) for node in expected["grounded_nodes"]}
        key = Path(record["manual"]).stem
        initial = catalog.search(answer["query"], limit=12, doc_key=key)[:8]
        first = answer["groups"][0] if answer["groups"] else None
        citations = [(item["article_id"], _item_quotes(item)) for item in (first["items"] if first else [])]
        retrieved = paragraph_ids(((row["article_id"], []) for row in answer["candidates"]), catalog, required)
        initial_ids = paragraph_ids(((row["article_id"], []) for row in initial), catalog, required)
        cited = paragraph_ids(citations, catalog, required)
        results.append({
            "id": record["id"], "kind": expected["kind"], "hops": expected["hops"],
            "required_paragraphs": sorted(required, key=int),
            "hop1_paragraphs": sorted(initial_ids, key=int),
            "candidate_paragraphs": sorted(retrieved, key=int),
            "first_group_paragraphs": sorted(cited, key=int),
            "first_group": first["completeness"] if first else None,
            "time_ms": answer["timings_ms"]["total_to_cards"],
        })
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("answers", type=Path)
    parser.add_argument("gold", type=Path)
    parser.add_argument("freeze", type=Path)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    frozen = json.loads(args.freeze.read_text("utf8"))
    if sha256_file(args.gold) not in frozen["gold_hashes"]:
        raise ValueError("Gold does not match the frozen questionnaire")
    catalog = Catalog(args.library)
    try:
        rows = measure(json.loads(args.answers.read_text("utf8")), json.loads(args.gold.read_text("utf8")), catalog)
    finally:
        catalog.close()
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(rows, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()