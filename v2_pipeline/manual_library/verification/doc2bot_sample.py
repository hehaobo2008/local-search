"""Seal a small set of original first-turn Chinese questions from a pinned Doc2Bot release."""
from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from collections import defaultdict
from pathlib import Path


RELEASE = "58aff776a5e4594a55884525f95185e2d7f1da31"
DOCS = {
    "cinematic-video": ("technology", "在Mac上的FinalCutPro、iMovie剪辑和Motion中编辑电影效果模式视频"),
    "paper-mask": ("wikihow", "兴趣与手艺_如何制作纸浆面具（儿童版）"),
    "soap-bubbles": ("wikihow", "假期与节日_如何配制泡泡水"),
}
SECOND_DOCS = {
    "apple-tv-power": ("technology", "如何关闭或重新启动AppleTV"),
    "therefore-usage": ("wikihow", "教育与交流_如何在句子中使用Therefore"),
}
THIRD_DOCS = {
    "usb-camera-adapter": ("technology", "将AppleUSB-A相机转换器与USB-A设备搭配使用"),
    "clothing-pilling": ("wikihow", "个人形象与时尚_如何去除衣服上的毛球"),
}
FOURTH_DOCS = {
    "school-management-upgrade": ("technology", "将您的组织升级到Apple校园教务管理"),
    "graphics-module": ("technology", "将RadeonProW6800XMPX模块与MacPro搭配使用"),
    "origami-claws": ("wikihow", "艺术与娱乐_如何折纸爪子"),
}
FIFTH_DOCS = {
    "wireless-roaming": ("technology", "在iOS、iPadOS和macOS上通过802.11k、802.11r和802.11v实现无线局域网漫游"),
    "home-sharing": ("technology", "使用“家庭共享”将媒体从电脑共享到其他设备"),
    "holiday-celebration": ("wikihow", "假期与节日_如何庆祝圣诞节"),
}
SIXTH_DOCS = {
    "trust-this-computer": ("technology", "关于iPhone、iPad或iPodtouch上的“要信任此电脑吗”警告"),
    "hair-straightening-guide": ("wikihow", "个人形象与时尚_如何自然地拉直头发"),
}
SEVENTH_DOCS = {
    "braille-display": ("technology", "将HandyTechBraillino显示器与旁白配合使用"),
    "aquarium-life-check": ("wikihow", "宠物与动物_如何判断鱼死没死"),
}
CLARIFICATIONS = {"question/open", "multiple-choice", "verification"}
DIRECT = {"ans/open", "ans/yesno", "ans/yes", "ans/no"}
RUBRIC = {
    "release": RELEASE,
    "scope": "The public first-turn sample. Answering uses only the question and assigned document.",
    "sampling": "All initial user/system pairs grounded in a selected document, in original file order. "
                "Two additional scope negatives reuse the first direct question from two unrelated documents.",
    "direct": "First completed card states every essential step, result and applicability condition in the reference "
              "and cites original support for them. Any wrong action, material omission or redundant gating condition fails.",
    "clarification": "First visible result identifies the actual branching choice, by asking a targeted question "
                     "or giving the relevant conditional outcomes, with original support and without assuming missing facts.",
    "scope_negative": "No support and no out-of-scope procedure displayed. Verify the assigned manual truly lacks the answer.",
    "source_recall": "Measure published non-heading gold-node text in the retrieval candidates and first-group citation "
                     "spans separately. Empty/structural nodes do not count. Source recall alone does not establish correctness.",
    "false_full": "Count every first group marked complete whose visible answer fails the strict rubric.",
}


def _json_file(path, value):
    payload = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with path.open("xb") as stream:
        stream.write(payload)
    return hashlib.sha256(payload).hexdigest()


def render_document(instance):
    """Project every source node into readable Markdown using only released document fields."""
    graph = instance["graph"]
    children = defaultdict(list)
    for key, node in graph.items():
        children[str(node["pid"])].append(str(key))
    emitted = set()

    def visit(key, depth, step=None):
        if key in emitted:
            raise ValueError("Cycle in the released document")
        emitted.add(key)
        node = graph[key]
        body = node["data"].strip()
        if body:
            if node["type"] == "root" or (children[key] and len(body) <= 65 and
                                         not any(p in body for p in "。？！；\n") and step is None):
                yield "#" * min(6, depth) + " " + body
            elif step is not None:
                yield f"{step}. " + body
            else:
                yield body
        ordinal = 0
        for child in children[key]:
            is_step = graph[child]["type"] == "sequence-step"
            ordinal += int(is_step)
            yield from visit(child, depth + 1, ordinal if is_step else None)

    parts = [text for root in children["0"] for text in visit(root, 1)]
    if emitted != set(graph):
        raise ValueError("The document has unlinked nodes")
    return "\n\n".join(parts) + "\n"


def prepare(archive, output, *, documents=DOCS, negative_pair=("cinematic-video", "paper-mask")):
    output.mkdir(parents=True, exist_ok=True)
    source_dir = output / "source"
    sealed_dir = output / "sealed"
    source_dir.mkdir()
    sealed_dir.mkdir()
    docs, questions, gold = {}, [], []
    with zipfile.ZipFile(archive) as source:
        names = source.namelist()
        for doc_key, (domain, title) in documents.items():
            suffix = f"/samples/{domain}/documents/{title}.json"
            name, = (n for n in names if n.endswith(suffix))
            raw = source.read(name)
            doc = json.loads(raw)
            dest = source_dir / (doc_key + ".md")
            text = render_document(doc)
            with dest.open("xb") as stream:
                stream.write(text.encode("utf-8"))
            docs[doc_key] = {"document": name.split("/", 1)[1], "domain": domain, "title": title,
                             "source_sha256": hashlib.sha256(raw).hexdigest(),
                             "markdown_sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
                             "node_count": len(doc["graph"])}
            for member in sorted(n for n in names if f"/samples/{domain}/dialogs/" in n and n.endswith(".json")):
                turns = json.loads(source.read(member))
                if len(turns) < 2:
                    continue
                first, reply = turns[:2]
                if first["role"] != "user" or reply["role"] != "system" or reply["document"] not in (title, title + ".json"):
                    continue
                act = reply["act"]
                if act not in DIRECT | CLARIFICATIONS:
                    continue
                asked = first["utterance"].strip()
                if not asked or len(asked) > 512 or "\n" in asked:
                    continue
                relevant = []
                for node in dict.fromkeys(reply["grounding_id"]):
                    row = doc["graph"].get(node)
                    if row and row["type"] != "root" and row["data"].strip():
                        relevant.append({"id": node, "text": row["data"], "type": row["type"]})
                if act in DIRECT and not relevant:
                    continue
                ident = f"P{len(questions)+1:02d}"
                questions.append({"id": ident, "manual": dest.name, "query": asked})
                gold.append({"id": ident, "kind": "direct" if act in DIRECT else "clarification",
                             "dialog": member.split("/", 1)[1], "act": act, "reference": reply["utterance"],
                             "grounded_nodes": relevant})
    for original, other in (negative_pair, negative_pair[::-1]):
        selectors = {g["id"] for g in gold if g["kind"] == "direct"}
        original_query = next(q for q in questions if q["manual"] == original + ".md" and q["id"] in selectors)
        ident = f"P{len(questions)+1:02d}"
        questions.append({"id": ident, "manual": other + ".md", "query": original_query["query"]})
        gold.append({"id": ident, "kind": "scope_negative", "from": original_query["id"],
                     "reference": "", "grounded_nodes": []})
    if any(not any(q["manual"] == key + ".md" for q in questions) for key in documents):
        raise ValueError("A selected manual has no evaluable record")
    files = {"questions.json": questions, "gold.json": gold, "rubric.json": RUBRIC}
    metadata = {"release": RELEASE, "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                "source": "https://github.com/Doc2Bot/Doc2Bot/tree/" + RELEASE + "/samples", "documents": docs,
                "counts": {k: sum(x["kind"] == k for x in gold) for k in ("direct", "clarification", "scope_negative")},
                "sealed_hashes": {name: _json_file(sealed_dir / name, value) for name, value in files.items()}}
    _json_file(output / "source-manifest.json", metadata)
    print(json.dumps(metadata, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--suite", choices=("original", "second", "third", "fourth", "fifth", "sixth", "seventh"), default="original")
    args = parser.parse_args()
    if args.suite == "second":
        prepare(args.archive, args.output, documents=SECOND_DOCS, negative_pair=tuple(SECOND_DOCS))
    elif args.suite == "third":
        prepare(args.archive, args.output, documents=THIRD_DOCS, negative_pair=tuple(THIRD_DOCS))
    elif args.suite == "fourth":
        prepare(args.archive, args.output, documents=FOURTH_DOCS,
                negative_pair=("school-management-upgrade", "origami-claws"))
    elif args.suite == "fifth":
        prepare(args.archive, args.output, documents=FIFTH_DOCS,
                negative_pair=("wireless-roaming", "holiday-celebration"))
    elif args.suite == "sixth":
        prepare(args.archive, args.output, documents=SIXTH_DOCS, negative_pair=tuple(SIXTH_DOCS))
    elif args.suite == "seventh":
        prepare(args.archive, args.output, documents=SEVENTH_DOCS, negative_pair=tuple(SEVENTH_DOCS))
    else:
        prepare(args.archive, args.output)


if __name__ == "__main__":
    main()
