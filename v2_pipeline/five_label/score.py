"""Offline audit. Never import grading data into a retrieval, inference or training process."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from math import ceil
from pathlib import Path
from statistics import mean, median

import pymupdf

from .benchmark import unique_fields
from .budget import MODELS, bank, window
from .core import INSTRUCTION, answer
from .pool import (canonical, check, digest, highlightable, load, located, rows_in_snapshot,
                   save, verified_pdf_bytes)


def fingerprint(obj):
    return sha256(canonical(obj).encode()).hexdigest()


def lines(path, stamp):
    check(digest(path) == stamp, "Changed transcript")
    return [json.loads(line, object_pairs_hook=unique_fields)
            for line in path.read_text("utf8").splitlines()]


def criteria(archive, report, grader):
    check(digest(grader) == report["grader_sha256"], "Wrong scorer")
    spec = spec_from_file_location("sealed_grade", grader)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    keys = {}
    for study in report["studies"]:
        inputs = study["inputs"]
        path, = [p for p in inputs if p.endswith("grading.json")]
        gold = {x["id"]: x for x in load(path, inputs[path])}
        records = lines(archive / study["results"], study["results_sha256"])
        deleted = study["version"] == "deleted"
        for d, record in zip(study["details"], records, strict=True):
            check(d["id"] == record["id"], "Different question order")
            item = dict(gold[d["id"]])
            if deleted:
                item["answerable"] = False
            known = module.grade(record, item)
            old = d["current"]
            check(known["strict"] == old["strict"] and known["counts"]["cited"] == old["cited"]
                  and item["answerable"] == old["answerable"], "Score drift on the source archive")
            key = study["study"] + "/" + d["id"]
            keys[key] = (item, study["domain"], deleted, known["counts"]["packet"])
    return module, keys


def replay(row, record, plan, tier):
    packet = window(record, plan)
    check(fingerprint(packet) == plan["question_and_evidence_sha256"], "Packet mismatch")
    calls = iter(row["calls"])
    used = []

    def read(body, schema):
        c = next(calls)
        hop = len(used)
        check(fingerprint([body, schema]) == c["input_sha256"] and hop + 1 == c["hop"], "Prompt drift")
        check(c["estimated_tokens"] == plan["counts"][hop][tier] and
              abs(c["prompt_tokens"] - c["estimated_tokens"]) <= 8 and
              c["prompt_tokens"] + plan["max_output"] <= plan["budget"] and
              c["output_tokens"] <= plan["max_output"], "Budget violation")
        used.append(c["input_sha256"])
        try:
            return json.loads(c["response"], object_pairs_hook=unique_fields) if c["reason"] == "stop" else None
        except (ValueError, TypeError):
            return None

    card = answer(packet, read, highlightable)
    check(card == row["card"] and 1 <= len(used) <= 2 and next(calls, None) is None, "Decision drift")
    return packet, card


def page_audit(studies, selected):
    """Reopen the pinned PDFs and locate every delivered source again, down to the boxes."""
    seen = set()
    for st in studies:
        path, = [f for f in st["inputs"] if f.endswith("-run-seal.json")]
        cfg = load(path, st["inputs"][path])
        doc, = cfg["snapshots"]
        snap = cfg["snapshots"][doc]
        records = rows_in_snapshot(Path(cfg["library"]), doc, snap)
        origin = next(iter(records.values()))
        sha = origin["source_sha256"]
        if sha in seen:
            continue
        with pymupdf.open(stream=verified_pdf_bytes(origin), filetype="pdf") as pdf:
            for cite in selected.get(sha, {}).values():
                raw = records[cite["article_id"]]
                found = located(pdf, raw, cite["start"], cite["end"])
                check(highlightable(found) and found == cite, "Page/quote/coordinates mismatch")
                for page, rects in found["highlights"].items():
                    area = pdf[int(page) - 1].cropbox
                    check(rects and all(not (pymupdf.Rect(r) & area).is_empty for r in rects),
                          "Highlight outside the page")
        seen.add(sha)
    check(set(selected) <= seen, "Unknown PDF")


def assess(grade, key, row, packet, card, selected):
    gold, domain, deleted, original_pool = key
    # One quote cited in several subquestions counts once on a card.
    citations = {c["id"]: c for item in card["items"] for c in item["citations"]}
    quotes = []
    for c in citations.values():
        cite = {k: v for k, v in c.items() if k != "id"}
        batch = selected.setdefault(c["sha256"], {})
        location = (c["article_id"], c["start"], c["end"])
        check(batch.setdefault(location, cite) == cite, "One location carries different texts")
        quotes.append({**cite, "highlight_pages": list(map(int, cite["highlights"]))})
    groups = [{"completeness": card["status"], "citations": quotes}]
    stub = dict(groups=groups, events={}, id=gold["id"], calls=[], packets=[],
                ranker_timing=[], latency_ms=row["elapsed_ms"])
    score = grade.grade(stub, gold)

    def coverage(rounds):
        visible = {span["id"]: span for blocks in rounds for b in blocks
                   for span in b["spans"] if span["id"]}
        return grade.count_facets(grade.joined((s["doc_key"], s["page"], s["quote"])
                                               for s in visible.values()), gold)

    calls = row["calls"]
    counts = score["counts"]
    return {"key": row["key"], "domain": domain, "deleted": deleted,
            "original_pool": original_pool, "first_window": coverage(packet["rounds"][:1]),
            "visible": coverage(packet["rounds"][:len(calls)]), "possible": coverage(packet["rounds"]),
            "needed": counts["needed"], "cited": counts["cited"],
            "labels": [i["label"] for i in card["items"]],
            "invalid": sum(not i["verified"] for i in card["items"]),
            "calls": len(calls), "elapsed_ms": row["elapsed_ms"],
            **{k: score[k] for k in ("answerable", "strict", "false_complete", "complete", "decision",
                                    "quote_count", "quote_highlighted", "wrong_document_quotes")}}


def summarize(rows):
    pos = [x for x in rows if x["answerable"]]
    neg = [x for x in rows if not x["answerable"]]
    times = sorted(x["elapsed_ms"] for x in rows)
    counts = {k: sum(x[k] for x in rows) for k in ("quote_count", "quote_highlighted",
                                                  "wrong_document_quotes", "calls", "invalid")}
    return {"questions": len(rows), "answerable": len(pos), "controls": len(neg),
            "needed": sum(x["needed"] for x in pos), "strict": sum(x["strict"] for x in pos),
            "false_controls": sum(x["complete"] for x in neg),
            "false_cuts": sum(x["deleted"] and x["complete"] for x in neg),
            "cuts": sum(x["deleted"] for x in neg),
            "incomplete_marked_complete": sum(x["false_complete"] for x in pos),
            "coverage": {k: {"all": sum(x[k] == x["needed"] for x in pos),
                             "points": sum(x[k] for x in pos)}
                         for k in ("original_pool", "first_window", "visible", "possible", "cited")},
            "median_ms": round(median(times), 3), "mean_ms": round(mean(times), 3),
            "p95_ms": times[ceil(.95 * len(times)) - 1], "elapsed_ms": round(sum(times), 3),
            "labels": dict(Counter(k for x in rows for k in x["labels"])), **counts}


def audit(path, archive, grader, root, stamp, output):
    plans = load(path / "windows.json", stamp)
    meta = load(path / "bank.json", plans["bank_sha256"])
    check(plans["instruction"] == INSTRUCTION and plans["models"] == MODELS, "Changed experiment")
    original = load(archive / "scores.json", meta["archive"])
    grade, keys = criteria(archive, original, grader)
    records = bank(path)
    check(list(keys) == [r["key"] for r in records], "Question mapping changed")
    runs, selected, identities = {}, {}, {}
    for ctx, schedule in plans["contexts"].items():
        for tier in MODELS:
            name = tier + "-" + ctx
            folder = root / name
            result = load(folder / "complete.json")
            setup = load(folder / "setup.json", result["setup_sha256"])
            check(setup["windows_sha256"] == stamp and str(setup["ctx"]) == ctx and setup["tier"] == tier
                  and setup["model"]["name"] == MODELS[tier], "Different run")
            check(identities.setdefault(tier, setup["model"]) == setup["model"], "Model changed")
            for file, sha in setup["source"].items():
                check(digest(Path(__file__).with_name(file)) == sha, "Code changed since the run")
            logs = lines(folder / "records.jsonl", result["records_sha256"])
            details = []
            for row, record, plan in zip(logs, records, schedule, strict=True):
                check(row["key"] == record["key"], "Different query")
                packet, card = replay(row, record, plan, tier)
                details.append(assess(grade, keys[row["key"]], row, packet, card, selected))
            all_scores = summarize(details)
            check(result["rows"] == len(details) == 47 and all_scores["answerable"] == 31 and
                  all_scores["needed"] == 66 and all_scores["calls"] == result["calls"], "Counts changed")
            domains = sorted({x["domain"] for x in details})
            runs[name] = {"model": setup["model"], "context": int(ctx), "summary": all_scores,
                          "by_domain": {d: summarize([x for x in details if x["domain"] == d]) for d in domains},
                          "details": details, "seal": digest(folder / "complete.json")}
            print(name, *(all_scores[k] for k in ("strict", "false_controls", "false_cuts", "quote_count",
                                                 "quote_highlighted", "calls", "median_ms", "p95_ms")),
                  all_scores["coverage"]["cited"], flush=True)
    page_audit(original["studies"], selected)
    save(output, {"archive_sha256": meta["archive"], "windows_sha256": stamp,
                  "grader_sha256": digest(grader), "source_revision": original["revision"],
                  "unique_pdf_locations": sum(map(len, selected.values())), "runs": runs})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("path", "archive", "grader", "root"):
        parser.add_argument(name, type=Path)
    parser.add_argument("stamp")
    parser.add_argument("output", type=Path)
    audit(**vars(parser.parse_args()))
