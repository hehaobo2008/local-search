"""Create observable paired controls *only after* full-book alternative-evidence review."""
from __future__ import annotations

import argparse
from pathlib import Path
import json

import pymupdf

from ..builder.bge_onnx_embedder import BgeOnnxEmbedder
from ..eval.retrieval import _bge_dir
from .pilot import fingerprint
from .pilot_index import build
from .pool import check, digest, load, save


def variant(name, removed, source, indices, expected, encoder):
    src = source / (name + ".pdf")
    key = name + "_v" + "_".join(str(n) for n in removed)
    target = source / (key + ".pdf")
    meta = load(src.with_suffix(".json"))
    check(meta["sha256"] == digest(src) == expected, "Source changed")
    # Keep page numbers fixed. No artificial marker, annotation, attachment or hidden text.
    check(not target.exists(), "Refuse to replace an existing source")
    with pymupdf.open(src) as pdf, pymupdf.open() as out:
        for i, page in enumerate(pdf):
            if i + 1 in removed:
                out.new_page(width=page.rect.width, height=page.rect.height)
            else:
                out.insert_pdf(pdf, from_page=i, to_page=i, links=False, annots=False)
        out.save(target, garbage=4, deflate=True, no_new_id=True)
    with pymupdf.open(target) as new, pymupdf.open(src) as pdf:
        check(len(new) == len(pdf) == meta["pages"], "Changed page count")
        for i, (before, after) in enumerate(zip(pdf, new, strict=True), 1):
            if i in removed:
                check(not after.get_contents() and not after.get_text(), "Hidden source still present")
            else:
                check(before.get_text() == after.get_text(), "Changed surviving text")
        meta.update(chars=sum(len(p.get_text()) for p in new), family=key, sha256=digest(target),
                    derivative=True, parent=name, blank_pages=removed, original_sha256=expected)
    save(target.with_suffix(".json"), meta)
    build(target, meta, indices / key, encoder)
    return key, {"parent": name, "parent_sha": expected, "sha256": meta["sha256"], "blank": removed}


def controls(source, indices, recipes, manifest, audit, bge=None):
    scope = load(manifest)
    candidates = load(recipes / "deletion-proposals.json")
    decisions = load(recipes / "sweep-decisions.json")
    receipt = load(audit / "seal.json")
    check(receipt["proposals_sha256"] == fingerprint(candidates), "Claims changed after review")
    encoder = BgeOnnxEmbedder(_bge_dir(bge))
    done, variants, pairs = {}, {}, []
    for item in candidates:
        identity = item["name"]
        signoff = decisions[identity]
        if not signoff["allow"]:
            continue
        book, removed = item["parent"], item["remove"]
        sha = scope["sources"][book]
        doc = load(audit / (book + ".json"), receipt["books"][book])
        seen = {n for entry in doc["calls"] for n in entry["pages"]}
        check(doc["sha256"] == sha and seen == set(range(1, doc["pages"] + 1)), "Audit missing pages")
        check(signoff["note"].strip() and set(removed) <= set(doc["semantic_hits"][identity]) and
              all(any(k in hits for hits in doc["text_hits"][identity].values()) for k in removed),
              "Need positive-control detection and disambiguation")
        anchor = item["anchor"]
        check(int(anchor.split(".")[0]) not in removed, "Reference removed")
        key = (book, tuple(removed))
        if key not in done:
            name, variant_info = variant(book, removed, source, indices, sha, encoder)
            variants[name] = variant_info
            done[key] = name
        name = done[key]
        original, counter = [{
            row["sid"]: row["quote"] for row in
            map(json.loads, (indices / k / "sentences.jsonl").read_text("utf8").splitlines())
        } for k in (book, name)]
        check(counter.get(anchor) == original[anchor] and all(s in original for s in item["refs"]) and
              not set(item["refs"]) <= set(counter), "Incorrect physical contrast")
        for cut in (False, True):
            pairs.append({"case": identity + (".b" if cut else ".a"), "pair": identity,
                          "kind": "referenced_gap" if cut else "referenced_intact",
                          "book": name if cut else book, "query": item["query"], "gloss": item["gloss"],
                          "judgments": [{"label": "NO_RULE" if cut else "SUPPORT",
                                         "anchors": [anchor] if cut else [anchor, *item["refs"]]}]})
    save(recipes / "variants.json", variants)
    save(recipes / "pairs-cuts.json", pairs)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    for field in ("source", "indices", "recipes", "manifest", "audit"):
        ap.add_argument(field, type=Path)
    ap.add_argument("--bge")
    controls(**vars(ap.parse_args()))
