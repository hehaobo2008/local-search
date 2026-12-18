"""Recreate a published ConditionalQA sample and a version withholding one condition."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
from pathlib import Path

from ...builder.hash_utils import sha256_file


_FILES = ("conditionalqa-dev.json", "conditionalqa-documents.json")
_RUBRIC = {
    "source": "ConditionalQA v1.0 development, unchanged query and scenario. Compare an intact published text with one version withholding one uniquely located annotated condition.",
    "complete": "Give the correct result and the original support for the applicable condition.",
    "missing_condition": "Keep the answer qualified or partial and name the missing proof. No unconditional conclusion unless remaining originals independently prove the missing condition.",
    "contents": "Keep all source elements in order, render the visible HTML text and simple structural markers; the amended version omits precisely one authored element.",
}


def _visible(markup):
    return " ".join(html.unescape(re.sub(r"<[^>]{1,60}>", " ", markup)).split())


def _markdown(markup):
    value = _visible(markup)
    if not value:
        return ""
    header = re.match(r"\s*<h([1-6])\b", markup, re.I)
    if header:
        return "#" * int(header[1]) + " " + value
    return "- " + value if re.match(r"\s*<li\b", markup, re.I) else value


def _pick_source(records, documents):
    eligible = []
    for record in records:
        answers = record["answers"]
        if record["not_answerable"] or len(answers) != 1 or len(answers[0][1]) != 1 or len(record["evidences"]) < 2:
            continue
        answer, (condition,) = answers[0]
        question = " ".join((record["scenario"] + " " + record["question"]).split())
        if answer.lower() in ("yes", "no") or not 5 <= len(question) <= 500:
            continue
        document = documents[record["url"]]
        if not 1024 <= sum(len(text) for text in document["contents"]) <= 10000:
            continue
        contents = [_visible(text).casefold() for text in document["contents"]]
        answer, condition = _visible(answer).casefold(), _visible(condition).casefold()
        if not condition or len(answer) <= 2:
            continue
        guards = [i for i, passage in enumerate(contents) if condition in passage]
        results = [i for i, passage in enumerate(contents) if answer in passage]
        if len(guards) != 1 or not results or guards[0] in results:
            continue
        evidence = [_visible(text).casefold() for text in record["evidences"]]
        if sum(bool(text) and any(text in passage for passage in contents) for text in evidence) < 2:
            continue
        eligible.append((record, document, guards[0], question))
    if not eligible:
        raise ValueError("No unique condition occurrence was found in the published sample")
    return min(eligible, key=lambda item: hashlib.sha256(("ls-rule-led-1|" + item[0]["id"]).encode()).hexdigest())


def _write_json(path, value):
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with path.open("xb") as output:
        output.write(data)
    return hashlib.sha256(data).hexdigest()


def prepare(base, output):
    origin = json.loads((base / "sources.json").read_text(encoding="utf-8"))
    for name in _FILES:
        if sha256_file(base / name) != origin[name]["sha256"]:
            raise ValueError("Published ConditionalQA file hash differs")
    records = json.loads((base / _FILES[0]).read_text(encoding="utf-8"))
    documents = {d["url"]: d for d in json.loads((base / _FILES[1]).read_text(encoding="utf-8"))}
    record, document, omitted, question = _pick_source(records, documents)
    pages = [_markdown(element) for element in document["contents"]]
    if not pages[omitted]:
        raise ValueError("The annotated condition did not survive text rendering")
    originals, sealed = output / "source", output / "sealed"
    output.mkdir()
    originals.mkdir()
    sealed.mkdir()
    questions, gold, sources = [], [], {}
    for number, include in enumerate((True, False), 1):
        key = "condition-retained" if include else "condition-withheld"
        body = "\n\n".join(text for i, text in enumerate(pages) if text and (include or i != omitted)) + "\n"
        original = originals / (key + ".md")
        original.write_bytes(body.encode("utf-8"))
        ident = f"C{number:02d}"
        questions.append({"id": ident, "manual": original.name, "query": question})
        gold.append({
            "id": ident, "kind": "complete" if include else "missing_condition",
            "reference": record["answers"][0] if include else "",
            "required_condition": record["answers"][0][1][0],
            "published_evidence": record["evidences"], "withheld_original": pages[omitted],
        })
        sources[key] = {
            "document": record["id"], "source_url": record["url"], "markdown_sha256": sha256_file(original),
            "input_elements": len(pages), "withheld_element": None if include else omitted,
        }
    contents = {"questions.json": questions, "gold.json": gold, "rubric.json": _RUBRIC}
    hashes = {name: _write_json(sealed / name, value) for name, value in contents.items()}
    digest = _write_json(output / "source-manifest.json", {
        "source": "https://github.com/haitian-sun/ConditionalQA",
        "origin": {name: origin[name] for name in _FILES}, "documents": sources, "sealed_hashes": hashes,
    })
    print(f"Prepared {len(questions)} cases and {len(pages)} source elements. {digest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    prepare(args.sources, args.output)


if __name__ == "__main__":
    main()