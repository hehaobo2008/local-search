"""Compile hand-checked hypotheses against real retrieval ranks, without model training."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

import pymupdf

from ..builder.bge_onnx_embedder import BgeOnnxEmbedder
from ..eval.retrieval import _bge_dir
from ..manual_library.pdf_reader import _quote_bounds
from .budget import Budget, output_budget
from .core import INSTRUCTION, LABELS, answer, message, render_block, targets
from .pilot_index import Index, encode
from .pool import canonical, check, digest, highlightable, load, save


def fingerprint(value):
    return sha256(canonical(value).encode("utf-8")).hexdigest()


def read_cases(folder):
    jobs = []
    for f in sorted(folder.glob("seeds-*.json")):
        for seed in load(f):
            for k, label in (("support", "SUPPORT"), ("refute", "REFUTE"),
                             ("fact", "NEED_FACT"), ("mismatch", "NO_RULE")):
                if not seed[k]:
                    continue
                q = seed[k]
                refs = seed.get("uses", {}).get(k, [seed["sids"]] * len(targets(q)))
                jobs.append({"case": seed["key"] + "." + k, "pair": seed["key"], "kind": k, "query": q,
                             "book": seed["family"], "gloss": seed["retrieval"],
                             "judgments": [{"label": label, "anchors": sids} for sids in refs]})
    for f in sorted(folder.glob("pairs-*.json")):
        jobs.extend(load(f))
    check(len(set(j["case"] for j in jobs)) == len(jobs), "Duplicate case name")
    for job in jobs:
        check(len(job["judgments"]) == len(targets(job["query"])), "Check subquestions: " + job["case"])
        check(all(j["label"] in LABELS and (j["label"] == "IRRELEVANT") == (not j["anchors"])
                  for j in job["judgments"]), "Check proof: " + job["case"])
    return jobs


def rank_query(job):
    return job["query"] + ((" " + job["gloss"]) if job.get("gloss") else "")


def bind(book, pdf, row, cached):
    key = row["sid"]
    if key not in cached:
        pg = row["page"]
        bounds = _quote_bounds(pdf[pg - 1], row["quote"])
        cached[key] = {"article_id": book["family"] + "/" + key, "sha256": book["sha256"],
                       "sid": key, "page": pg, "quote": row["quote"],
                       "highlights": {str(pg): [[round(c, 3) for c in b] for b in bounds]}}
    return cached[key]


def local_context(rows, pos, lang):
    """Expand a printed list as a unit, even when a page break interrupts an item."""
    lo = pos - 1 if pos and rows[pos - 1]["page"] == rows[pos]["page"] else pos
    hi = pos + 1
    if hi < len(rows) and rows[hi]["page"] == rows[pos]["page"]:
        hi += 1
    if lang == "zh":
        def entry(i):
            t = rows[i]["quote"]
            return t.startswith(("（", "(")) and any(c in t[1:7] for c in "）)")

        def continuation(i):
            return i > 0 and rows[i - 1]["page"] + 1 == rows[i]["page"] and (
                rows[i - 1]["quote"][-1] not in "。？！：；" and not entry(i))

        start = pos
        while start > 0 and pos - start < 14 and (entry(start) or continuation(start)):
            start -= 1
        stop = pos + 1
        while stop < len(rows) and stop - start < 16 and (entry(stop) or continuation(stop)):
            stop += 1
        lo, hi = min(lo, start), max(hi, stop)
    return range(lo, hi)


def pack(book, pdf, question, asks, ranked, costs, locations, positions, limit=2048):
    """Top RRF results and their immediate neighbors. This function never receives a gold ID."""
    taken, selected = set(), []
    src = book.document
    max_tokens = limit - 24 - output_budget(asks)
    for hit in ranked[:16]:
        pos = positions[hit["sid"]]
        if pos in taken:
            continue
        nearby = [n for n in local_context(book.rows, pos, src["lang"]) if n not in taken]
        spans = [bind(src, pdf, book.rows[n], locations) for n in nearby]
        if not all(highlightable(s) for s in spans):
            continue
        pages = sorted({s["page"] for s in spans})
        block = {"section": "p. " + ", ".join(map(str, pages)), "whole": False,
                 "rank": hit["rank"], "hit": hit["sid"], "spans": spans}
        trial, _ = numbered([*selected, block], question, asks)
        if max(costs.counts(trial).values()) > max_tokens:
            continue
        selected.append(block)
        taken.update(nearby)
        if len(selected) >= 8:
            break
    text, blocks = numbered(selected, question, asks)
    return blocks, text, costs.counts(text)


def numbered(groups, question, asks):
    # Alternate between rank order and page order by a pre-declared, label-independent hash.
    ordered = groups
    if int(sha256(question.encode()).hexdigest()[0], 16) % 2:
        ordered = sorted(groups, key=lambda b: tuple(map(int, b["spans"][0]["sid"].split("."))))
    seq, blocks = 0, []
    for block in ordered:
        spans = []
        for span in block["spans"]:
            seq += 1
            spans.append({"id": seq, **span})
        blocks.append({**block, "spans": spans})
    return message(question, asks, map(render_block, blocks)), blocks


def compile_example(job, src, blocks, body, counts, ranked):
    question = job["query"]
    asks = targets(question)
    ids = {c["sid"]: c["id"] for b in blocks for c in b["spans"]}
    proofs = {s for d in job["judgments"] for s in d["anchors"]}
    if not proofs <= ids.keys() or len(set(ids) - proofs) < 3:
        return None, {"case": job["case"], "missing": sorted(proofs - ids.keys()),
                      "ranks": {r["sid"]: r["rank"] for r in ranked if r["sid"] in proofs},
                      "window": list(ids)}
    gold = {k: {"label": item["label"], "proof": [ids[i] for i in item["anchors"]]}
            for k, item in zip(asks, job["judgments"], strict=True)}
    trace = []

    def teacher(prompt, schema):
        check(prompt == body, "Training and serving prompts differ")
        trace.append(fingerprint([prompt, schema]))
        return gold

    card = answer({"question": question, "targets": asks, "rounds": [blocks]}, teacher, highlightable)
    check(all(t["verified"] for t in card["items"]) and len(trace) == 1, "Invalid targets")
    text = json.dumps(gold, ensure_ascii=False, separators=(",", ":"))
    messages = [{"role": "system", "content": INSTRUCTION}, {"role": "user", "content": body},
                {"role": "assistant", "content": text}]
    return {"case": job["case"], "pair": job["pair"], "kind": job["kind"], "book": job["book"],
            "lang": src["lang"], "source": src["sha256"], "query": question, "targets": asks,
            "search": rank_query(job), "labels": gold, "card_status": card["status"],
            "input_sha256": trace[0], "messages": messages, "prompt_tokens": counts,
            "result_sha256": fingerprint(messages), "blocks": blocks,
            "ranked": [{k: v for k, v in item.items() if k != "quote"} for item in ranked[:16]]}, None


def compile_all(source, indices, recipes, manifest, output, q3, q35, bge=None):
    scope = load(manifest)
    jobs = read_cases(recipes)
    variants = load(recipes / "variants.json") if (recipes / "variants.json").exists() else {}
    accepted, skipped, by_doc = [], [], defaultdict(list)
    for j in jobs:
        by_doc[j["book"]].append(j)
    encoder = BgeOnnxEmbedder(_bge_dir(bge))
    costs = Budget(q3, q35)
    output.mkdir(parents=True, exist_ok=False)
    for name, tests in by_doc.items():
        parent = variants[name]["parent"] if name in variants else name
        check(parent in scope["sources"] and name not in scope["excluded_families"], "Outside pilot")
        key = scope["sources"][parent]
        if name in variants:
            check(variants[name]["parent_sha"] == key, "Incorrect counterfactual source")
            key = variants[name]["sha256"]
        path = source / (name + ".pdf")
        check(Path(name).name == name and key == digest(path) and key not in scope["excluded_hashes"],
              "Wrong source file")
        book = Index(indices / name, encoder)
        check(book.document["sha256"] == key, "Incorrect index")
        pos = {r["sid"]: n for n, r in enumerate(book.rows)}
        vectors = encode(encoder, [rank_query(j) for j in tests], query=True)
        locations = {}
        with pymupdf.open(path) as pdf:
            for j, v in zip(tests, vectors, strict=True):
                ranks = book.search(rank_query(j), v)
                blocks, text, counts = pack(book, pdf, j["query"], targets(j["query"]), ranks, costs, locations, pos)
                row, error = compile_example(j, book.document, blocks, text, counts, ranks)
                if error:
                    skipped.append(error)
                else:
                    check(max(len(enc.encode(row["messages"][2]["content"], add_special_tokens=False).ids)
                              for enc in (costs.q3, costs.q35)) <= output_budget(row["targets"]),
                          "Target cannot be decoded under the serving budget")
                    accepted.append(row)
        print(name, len(tests), "cumulative kept", len(accepted), "rejected", len(skipped), flush=True)
    check(len({e["input_sha256"] for e in accepted}) == len(accepted), "Duplicate input")
    with (output / "candidate.jsonl").open("x", encoding="utf8", newline="\n") as f:
        for row in accepted:
            f.write(canonical(row) + "\n")
    save(output / "rejected.json", skipped)
    save(output / "receipt.json", {"total": len(jobs), "accepted": len(accepted), "rejected": len(skipped),
         "scope": digest(manifest), "recipes": {f.name: digest(f) for f in sorted(recipes.glob("*.json"))},
         "indices": {name: digest(indices / name / "seal.json") for name in by_doc},
         "candidates_sha256": digest(output / "candidate.jsonl"), "code": {
             k: digest(Path(__file__).with_name(k)) for k in ("pilot.py", "pilot_index.py", "core.py")},
         "labels": dict(Counter(d["label"] for r in accepted for d in r["labels"].values()))})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("source", "indices", "recipes", "manifest", "output", "q3", "q35"):
        parser.add_argument(k, type=Path)
    parser.add_argument("--bge")
    compile_all(**vars(parser.parse_args()))
