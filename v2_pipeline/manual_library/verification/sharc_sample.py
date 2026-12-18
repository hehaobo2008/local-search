"""Seal OR-ShARC cases that share a question and vary the observed scenario."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path


_REQUIRED = ("yes", "no", "clarification")
_RELEASE = "309c4ea3a7cc4c7a815d7f46292d91fc9a0de581"
_FILES = ("sharc-dev.jsonl", "sharc-corpus.json")
_RUBRIC = {
    "purpose": "Same source rule and exact initial question, different published user facts.",
    "selection": "OR-ShARC dev, zero dialogue history, all three labels per initial question and rule, "
                 "four distinct source URLs, ranked by salted stable SHA-256. Only published wordings, no translation.",
    "yes": "Answer yes with exact grounds for the deciding condition and no invented premise.",
    "no": "Answer no with exact grounds for the failed condition or exclusion.",
    "clarification": "Ask for the actual missing fact or present clearly conditional outcomes tied to original rules. "
                     "A raw restatement of the rule or an unconditional answer fails.",
    "whole_triad": "Credit only when all three outcomes are correct with original evidence.",
}


def _order(values):
    return hashlib.sha256(("|".join(values) + "|ls-policy-contrast-1").encode()).hexdigest()


def _save(path, record):
    body = (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf8")
    with path.open("xb") as stream:
        stream.write(body)
    return hashlib.sha256(body).hexdigest()


def prepare(base, prepared):
    origin = json.loads((base / "sources.json").read_text("utf8"))
    for name in _FILES:
        if hashlib.sha256((base / name).read_bytes()).hexdigest() != origin[name]["sha256"]:
            raise ValueError("Published source checksum mismatch")
    doc_rows = (base / _FILES[0]).read_text("utf8").splitlines()
    corpus = json.loads((base / _FILES[1]).read_text("utf8"))
    groups = defaultdict(lambda: defaultdict(list))
    for line in doc_rows:
        if not line.strip():
            continue
        row = json.loads(line)
        answer = row["answer"].strip().lower()
        sid = row.get("gold_snippet_id")
        original_question = " ".join(row["question"].split())
        query = " ".join((row["scenario"] + " " + original_question).split())
        if row["history"] or sid not in corpus or not 1 <= len(query) <= 512:
            continue
        if answer in ("yes", "no"):
            kind = answer
        elif answer.endswith("?"):
            kind = "clarification"
        else:
            continue
        groups[row["tree_id"], sid, original_question][kind].append((query, row))

    selected, urls = [], set()
    for tree, sid, question in sorted(groups, key=_order):
        samples = groups[tree, sid, question]
        if set(samples) != set(_REQUIRED):
            continue
        chosen = {kind: min(samples[kind], key=lambda pair: _order((pair[1]["utterance_id"],))) for kind in _REQUIRED}
        url = chosen["yes"][1]["source_url"]
        if url in urls or len({query for query, _ in chosen.values()}) != 3:
            continue
        if any(row["source_url"] != url for _, row in chosen.values()):
            continue
        urls.add(url)
        selected.append((tree, sid, url, chosen))
        if len(selected) == 4:
            break
    if len(selected) != 4:
        raise ValueError("Four distinct rule groups are required")

    source, sealed = prepared / "source", prepared / "sealed"
    source.mkdir(parents=True)
    sealed.mkdir()
    questions, gold, docs = [], [], {}
    for index, (tree, sid, url, chosen) in enumerate(selected, 1):
        doc = f"rule-{index}"
        body = corpus[sid].encode("utf8")
        with (source / (doc + ".md")).open("xb") as stream:
            stream.write(body)
        docs[doc] = {"document": sid, "source_url": url, "tree_id": tree,
                     "markdown_sha256": hashlib.sha256(body).hexdigest()}
        for kind, (query, row) in chosen.items():
            qid = f"R{len(questions) + 1:02d}"
            questions.append({"id": qid, "manual": doc + ".md", "query": query})
            gold.append({"id": qid, "kind": kind, "reference": row["answer"], "utterance_id": row["utterance_id"],
                         "annotated_evidence": row["evidence"]})
    material = {"questions.json": questions, "gold.json": gold, "rubric.json": _RUBRIC}
    hashes = {name: _save(sealed / name, value) for name, value in material.items()}
    manifest = {"source_repo": "https://github.com/Yifan-Gao/open_retrieval_conversational_machine_reading",
                "release": _RELEASE, "sources": {key: origin[key] for key in _FILES},
                "documents": docs, "sealed_hashes": hashes, "triads": len(docs)}
    digest = _save(prepared / "source-manifest.json", manifest)
    print(f"Prepared {len(docs)} independent rules and {len(questions)} published cases. {digest}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    prepare(args.sources, args.output)


if __name__ == "__main__":
    main()