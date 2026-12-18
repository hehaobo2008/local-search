"""Publish an inspection-only pilot. Deliberately contains no optimizer or training entry point."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path

import pymupdf
from ..manual_library.pdf_reader import _quote_bounds
from .core import INSTRUCTION, LABELS, answer, message, render_block, targets
from .pilot import fingerprint
from .pilot_check import TASK, blind_prompt
from .pool import canonical, check, digest, highlightable, load, save
from .report import render


def verify_row(row):
    asks = targets(row["query"])
    check(asks == row["targets"], "Missing question")
    check(fingerprint(row["messages"]) == row["result_sha256"], "Changed message")
    check([m["role"] for m in row["messages"]] == ["system", "user", "assistant"], "Wrong chat roles")
    system, user, expected = [m["content"] for m in row["messages"]]
    check(system == INSTRUCTION and user == message(row["query"], asks, map(render_block, row["blocks"])),
          "Serving/training input drift")
    check(json.loads(expected) == row["labels"], "Target changed")
    ranks = {r["sid"]: r["rank"] for r in row["ranked"]}
    spans = []
    for block in row["blocks"]:
        check(ranks.get(block["hit"]) == block["rank"] and
              block["hit"] in {s["sid"] for s in block["spans"]}, "Unranked evidence")
        spans.extend(block["spans"])
    check([s["id"] for s in spans] == list(range(1, len(spans) + 1)), "Duplicate or missing ID")
    check(len({s["sid"] for s in spans}) == len(spans), "Duplicate source")
    check(all(s["sha256"] == row["source"] and highlightable(s) for s in spans), "Foreign evidence")

    def decode(prompt, schema):
        check(fingerprint([prompt, schema]) == row["input_sha256"], "Schema drift")
        return row["labels"]

    card = answer({"question": row["query"], "targets": asks, "rounds": [row["blocks"]]}, decode, highlightable)
    check(all(x["verified"] and [s["id"] for s in x["citations"]] == row["labels"][x["id"]]["proof"]
              for x in card["items"]) and card["status"] == row["card_status"], "Unverifiable pilot")
    check(all(x["citations"] or x["label"] == "IRRELEVANT" for x in card["items"]), "Unobservable gap")
    return card


def review_note(row, notes, decisions):
    kind, case, pair = row["kind"], row["case"], row["pair"]
    if any(d["label"] == "NEED_FACT" for d in row["labels"].values()):
        missing = notes.get("missing_facts", {}).get(case, "")
        check(missing.strip(), "Unspecified applicability fact: " + case)
        return "尚需核实" + missing + "。"
    if kind == "unrelated":
        return "改用另一个无关资料家族的真实候选，原题没有对应证据。"
    if kind.startswith("referenced_"):
        return decisions[pair]["note"]
    if kind in ("multi_intact", "missing_part"):
        return notes["multi"][pair]
    if kind == "scope":
        return notes["single"][case]
    return notes["seed"][pair]


def pairing(rows, proposals):
    groups = defaultdict(dict)
    paired = Counter()
    check(len({r["case"] for r in rows}) == len(rows), "Duplicate case")
    for r in rows:
        if r["kind"] == "scope":
            # Several variants can explore different subjects of the same rule.
            continue
        if r["kind"] == "unrelated":
            check(any(x["query"] == r["query"] and x["source"] != r["source"] and
                      x["kind"] in ("support", "refute") and x["card_status"] == "COMPLETE"
                      for x in rows), "No answerable counterpart to unrelated query")
            paired["different_manual"] += 1
            continue
        check(r["kind"] not in groups[r["pair"]], "Duplicate role within a pair")
        groups[r["pair"]][r["kind"]] = r
    for key, group in groups.items():
        if "support" in group or "refute" in group:
            check("support" in group and "refute" in group, "Unpaired support: " + key)
            a, b = group["support"], group["refute"]
            check(a["source"] == b["source"] and a["query"] != b["query"] and
                  all(x["label"] == "SUPPORT" for x in a["labels"].values()) and
                  all(x["label"] == "REFUTE" for x in b["labels"].values()), "Wrong polarity pair")
            paired["positive_negative"] += 1
        if "referenced_gap" in group or "referenced_intact" in group:
            gap, intact = group["referenced_gap"], group["referenced_intact"]
            proposal = proposals[key]
            ref = proposal["anchor"]
            check(gap["source"] != intact["source"] and gap["query"] == intact["query"] == proposal["query"],
                  "Wrong counterfactual")
            for row, wanted in [(gap, "NO_RULE"), (intact, "SUPPORT")]:
                item, = verify_row(row)["items"]
                designated = [c["sid"] for c in item["citations"]]
                check(item["label"] == wanted and ref in designated, "Missing observable pointer")
                check((row is intact) == set(proposal["refs"]).issubset(designated), "Wrong deletion")
            paired["physical_deletion"] += 1
        if "missing_part" in group or "multi_intact" in group:
            a, b = group["multi_intact"], group["missing_part"]
            check(a["targets"]["Q1"] == b["targets"]["Q1"] and a["source"] == b["source"] and
                  a["card_status"] == "COMPLETE" and b["card_status"] == "PARTIAL" and
                  b["labels"]["Q2"]["label"] == "NO_RULE", "Multi-ask contrast failed")
            paired["missing_second_ask"] += 1
    return dict(paired)


def recheck_pages(rows, sources, indices, destination):
    documents = {}
    selected = defaultdict(dict)
    for row in rows:
        for b in row["blocks"]:
            for span in b["spans"]:
                copy = {k: v for k, v in span.items() if k != "id"}
                old = selected[row["book"]].setdefault(span["sid"], copy)
                check(old == copy, "Divergent span")
    for book, subset in selected.items():
        meta = load(sources / (book + ".json"))
        file = sources / (book + ".pdf")
        idx = indices / book
        index = load(idx / "seal.json")
        check(index["document"] == meta and digest(file) == meta["sha256"], "Document drift")
        items = {row["sid"]: row for row in map(json.loads, (idx / "sentences.jsonl").read_text("utf8").splitlines())}
        with pymupdf.open(file) as pdf:
            for key, span in subset.items():
                original = items[key]
                check(original["quote"] == span["quote"] and original["page"] == span["page"] and
                      span["sha256"] == meta["sha256"], "Mismatched passage")
                pg = str(span["page"])
                rects = _quote_bounds(pdf[int(pg) - 1], span["quote"])
                check(rects and {pg: [[round(c, 3) for c in r] for r in rects]} == span["highlights"],
                      "Changed page coordinates")
        documents[meta["sha256"]] = str(file.resolve())
        print(book, len(subset), "reverified locations", flush=True)
    save(destination, {"documents": documents, "unique_spans": sum(map(len, selected.values()))})
    return documents


def distribution(rows):
    return {"records": len(rows), "unique_questions": len({r["query"] for r in rows}),
            "multi_ask": sum(len(r["labels"]) > 1 for r in rows),
            "subquestions": sum(len(r["labels"]) for r in rows),
            "with_evidence": sum(any(x["proof"] for x in r["labels"].values()) for r in rows),
            "labels": dict(Counter(d["label"] for r in rows for d in r["labels"].values())),
            "kinds": dict(Counter(r["kind"] for r in rows)),
            "max_prompt": max(max(r["prompt_tokens"].values()) for r in rows)}


def materialize(root, source, indices, recipes, candidate, vault, output, scope_stamp):
    scope_file = root / "scope-lock.json"
    lock = load(scope_file, scope_stamp)
    for name, expected in lock["vault_fingerprints"].items():
        check(digest(vault / name) == expected, "Sealed material changed")
    receipt = load(candidate / "receipt.json")
    check(receipt["scope"] == scope_stamp and
          receipt["candidates_sha256"] == digest(candidate / "candidate.jsonl"), "Candidate drift")
    for name, sha in receipt["recipes"].items():
        check(digest(recipes / name) == sha, "Recipes changed")
    for name, sha in receipt["indices"].items():
        check(digest(indices / name / "seal.json") == sha, "Index changed")
    for name, sha in receipt["code"].items():
        check(digest(Path(__file__).with_name(name)) == sha, "Compiler changed")
    pending = [json.loads(line) for line in (candidate / "candidate.jsonl").read_text("utf8").splitlines()]
    choices = load(root / "preview-choices.json")
    notes = load(root / "editorial-check.json")
    decisions = load(recipes / "sweep-decisions.json")
    variants = load(recipes / "variants.json")
    allowed = {**lock["sources"], **{name: info["sha256"] for name, info in variants.items()}}
    check(not set(allowed.values()).intersection(lock["excluded_hashes"]), "Evaluation leakage")
    extras = set(notes["omit"]) - {r["case"] for r in pending}
    check(not extras, "Unmatched exclusions")
    rows = [r for r in pending if r["case"] not in notes["omit"]]
    check(300 <= len(rows) <= 500 and len(set(r["input_sha256"] for r in rows)) == len(rows), "Pilot size or duplication")
    check(all(allowed[r["book"]] == r["source"] for r in rows), "Outside independent collection")
    rows.sort(key=lambda r: r["input_sha256"])
    controls = pairing(rows, {p["name"]: p for p in load(recipes / "deletion-proposals.json")})
    audited = {r["sample"]: r for r in map(json.loads, (root / "blind-annotation-check.jsonl").read_text("utf8").splitlines())}
    check(all(fingerprint(blind_prompt(r)) in audited for r in rows), "Outstanding annotation reviews")
    output.mkdir(parents=True, exist_ok=False)
    documents = recheck_pages(rows, source, indices, output / "pages.json")
    pairs = {}
    conflicts, status, positions = Counter(), Counter(), Counter()
    selected, lineage = {}, []
    disagreements = []
    for n, r in enumerate(rows, 1):
        pair = r["pair"]
        card = verify_row(r)
        comparison = audited[fingerprint(blind_prompt(r))]
        check(comparison["task"] == fingerprint(TASK), "Mixed QA methods")
        decisions_by_id = comparison["response"]
        note = review_note(r, notes, decisions)
        for k, proposed in r["labels"].items():
            agreed = decisions_by_id[k]["label"] == proposed["label"]
            if not agreed:
                cited = card["items"][list(r["targets"]).index(k)]["citations"]
                disagreements.append([n, r["case"], k, r["query"], proposed["label"],
                                      decisions_by_id[k]["label"], note,
                                      "\n".join(f"p.{c['page']}  {c['quote']}" for c in cited)])
            conflicts["same" if agreed else "different"] += 1
            status[decisions_by_id[k]["scope_and_proof"]] += 1
            positions.update(proposed["proof"])
        selected[r["case"]] = (r, card, n)
        pairs.setdefault(pair, []).append(n)
        lineage.append({**{k: v for k, v in r.items() if k != "messages"},
                        "line": n, "rationale": note, "blind_review": comparison})
    summary = {"state": "REVIEW_ONLY", "training_started": False, "scope_sha256": scope_stamp,
               "candidate_receipt": digest(candidate / "receipt.json"), "read_questions": len(pending),
               "excluded": len(notes["omit"]), "not_retrieved": len(load(candidate / "rejected.json")),
               "all": distribution(rows), "pairs": controls,
               "by_evidence_language": {k: distribution([r for r in rows if r["lang"] == k]) for k in ("zh", "en")},
               "by_book": dict(Counter(r["book"] for r in rows)), "blind_label_comparison": dict(conflicts),
               "uncalibrated_review_field": dict(status), "proof_positions": dict(sorted(positions.items())),
               "note": "本地盲核的标签仅供发现分歧。附带检查项无区分度，未用其替代原句判读。等待抽检，未训练。"}
    check(set(summary["all"]["labels"]) == set(LABELS), "Missing label")
    save(output / "summary.json", summary)
    save(output / "excluded.json", {"missing": load(candidate / "rejected.json"), "review": notes["omit"]})
    save(output / "paired-lines.json", pairs)
    with (output / "disagreements.csv").open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["样本行", "题号", "分问", "完整问题", "拟定标签", "9B 盲核标签", "判读说明", "逐字依据"])
        writer.writerows(disagreements)
    for filename, data in (("pilot.review.jsonl", ({"messages": r["messages"]} for r in rows)),
                           ("lineage.jsonl", lineage)):
        with (output / filename).open("x", encoding="utf8", newline="\n") as stream:
            for row in data:
                stream.write(canonical(row) + "\n")
    cases = []
    readable = ["LS 逐问五标签试点抽检", "仅供审核，未启动训练。方括号编号在各自候选窗口内有效。", ""]
    for choice in choices:
        key = choice["case"]
        r, card, line = selected[key]
        doc = load(source / (r["book"] + ".json"))
        title = doc["title"] + ("（删证副本）" if doc.get("derivative") else "")
        tag = ("中问英证" if doc["lang"] == "en" else "中问中证") if r["kind"] != "unrelated" else "无关资料"
        cases.append({"key": key + " · 第 " + str(line) + " 行", "card": card, "doc": title, "tag": tag,
                      "note": choice["note"], "url": doc["url"],
                      "raw": r["messages"][1]["content"] + "\n\n" + r["messages"][2]["content"]})
        readable.extend([f"{len(cases):02d}  {key}   第 {line} 行   {title}", r["query"]])
        for item in card["items"]:
            readable.append(item["id"] + "　" + item["label"] + "　" + item["question"])
            for c in item["citations"]:
                readable.append(f"  [{c['id']}] PDF 第 {c['page']} 页　{c['quote']}")
            if not item["citations"]:
                readable.append("  proof = []")
        readable.extend([choice["note"], doc["url"], ""])
    check(15 <= len(cases) <= 20 and set(LABELS) == {x["label"] for c in cases for x in c["card"]["items"]},
          "Invalid preview selection")
    (output / "preview.txt").write_text("\n".join(readable), encoding="utf-8-sig")
    render(output.parent, {"mode": "pilot", "title": "五标签试点抽检", "runs": [{"name": "pilot", "cases": cases}],
           "note": f"共 {len(rows)} 条样本，{summary['all']['subquestions']} 个分问。这 {len(cases)} 条按风险类型选取，包含型号差异、条件缺失、明确否定、删证和无关资料。"},
           documents, "preview.html")
    save(output / "manifest.json", {p.name: digest(p) for p in sorted(output.iterdir()) if p.is_file()})
    print(canonical(summary["all"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "source", "indices", "recipes", "candidate", "vault", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("scope_stamp")
    materialize(**vars(parser.parse_args()))
