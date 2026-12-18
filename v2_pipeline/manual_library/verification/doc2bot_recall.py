"""Measure coverage of released Doc2Bot source nodes in saved LS output."""
from __future__ import annotations

import argparse
import json
import unicodedata
from pathlib import Path

from ...builder.hash_utils import sha256_file
from ..catalog import Catalog


def _normalized(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text) if not c.isspace())


def _candidate_spans(ids, catalog):
    rows = []
    for aid in dict.fromkeys(ids):
        item = catalog.get(aid)
        if not item:
            raise ValueError("Candidate no longer addresses a frozen source row")
        rows.append(item)
    rows.sort(key=lambda x: int(x["article_id"].rsplit(":p", 1)[1]))
    spans, previous = [], -2
    for item in rows:
        body = _normalized(item["text"])
        pos = int(item["article_id"].rsplit(":p", 1)[1])
        if spans and pos == previous + 1:
            spans[-1] += body
        else:
            spans.append(body)
        previous = pos
    return spans


def measure(answers, gold, catalog):
    rows = []
    expected = {x["id"]: x for x in gold}
    if len(answers) != len(expected) or {x["id"] for x in answers} != set(expected):
        raise ValueError("Answer IDs did not match the sealed rubric")
    for record in answers:
        answer = record["answer"]
        target = expected[record["id"]]
        candidates = _candidate_spans([x["article_id"] for x in answer["candidates"]], catalog)
        first = answer["groups"][0] if answer["groups"] else None
        quotes = []
        for item in (first["items"] if first else []):
            if item.get("segments"):
                original = item["full_text"]
                intervals = []
                for part in sorted(item["segments"], key=lambda part: part["start"]):
                    start, end = part["start"], part["end"]
                    if not 0 <= start < end <= len(original) or original[start:end] != part["quote"]:
                        raise ValueError("Citation differs from the authorized source")
                    if intervals and start <= intervals[-1][1]:
                        last_start, last_end = intervals.pop()
                        intervals.append((last_start, max(last_end, end)))
                    else:
                        intervals.append((start, end))
                quotes.extend(_normalized(original[a:b]) for a, b in intervals)
            else:
                quotes.append(_normalized(item["snippet"]))
        nodes = [node for node in target["grounded_nodes"] if node["type"] not in ("sequence", "root")]
        coverage = [{"node": node["id"],
                     "candidate": any(_normalized(node["text"]) in span for span in candidates),
                     "first_group": any(_normalized(node["text"]) in quote for quote in quotes)}
                    for node in nodes]
        rows.append({"id": record["id"], "kind": target["kind"], "mode": answer["mode"],
                     "first_group": first["completeness"] if first else None,
                     "procedure_units": len(answer.get("procedure_candidates", [])), "coverage": coverage,
                     "time_ms": answer["timings_ms"]["total_to_cards"]})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("answers", type=Path)
    parser.add_argument("gold", type=Path)
    parser.add_argument("freeze", type=Path)
    parser.add_argument("--library", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    freeze = json.loads(args.freeze.read_text(encoding="utf-8"))
    if sha256_file(args.gold) not in freeze["gold_hashes"]:
        raise ValueError("Gold file does not match the frozen manifest")
    cat = Catalog(args.library)
    try:
        rows = measure(json.loads(args.answers.read_text(encoding="utf-8")),
                       json.loads(args.gold.read_text(encoding="utf-8")), cat)
    finally:
        cat.close()
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(rows, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
