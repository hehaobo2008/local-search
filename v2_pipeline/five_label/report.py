"""Build a self-contained local reader plus page rasters from verified PC resources."""
from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
from statistics import median

import pymupdf

from .pool import check, digest, highlightable, load, save


def add_pages(cards, paths, target):
    """Use original page geometry, not model coordinates. Raster filenames are content-addressed."""
    pages = target / "pages"
    pages.mkdir(parents=True, exist_ok=True)
    locations = defaultdict(lambda: defaultdict(list))
    for row in cards:
        for item in row["card"]["items"]:
            for citation in item["citations"]:
                check(highlightable(citation), "Cannot publish a card without a location")
                citation["views"] = []
                for page, boxes in citation["highlights"].items():
                    locations[citation["sha256"]][int(page)].append((citation, boxes))
    count = 0
    for fingerprint, entries in locations.items():
        source = Path(paths[fingerprint]).resolve()
        check(digest(source) == fingerprint, "Original PDF replaced")
        with pymupdf.open(source) as pdf:
            for number, evidence in entries.items():
                pg = pdf[number - 1]
                path = pages / (fingerprint + "-" + str(number) + ".jpg")
                if not path.exists():
                    factor = min(2.5, 1880 / max(pg.rect.width, pg.rect.height))
                    image = pg.get_pixmap(matrix=pymupdf.Matrix(factor, factor), alpha=False,
                                          colorspace=pymupdf.csRGB, annots=False)
                    image.save(path, jpg_quality=86)
                count += 1
                for c, boxes in evidence:
                    rects = []
                    for coords in boxes:
                        rect = (pymupdf.Rect(coords) * pg.rotation_matrix) & pg.rect
                        check(not rect.is_empty, "Empty location")
                        rects.append([round(100 * val / extent, 5) for val, extent in (
                            (rect.x0, pg.rect.width), (rect.y0, pg.rect.height),
                            (rect.width, pg.rect.width), (rect.height, pg.rect.height))])
                    c["views"].append({"page": number, "image": "pages/" + path.name,
                                       "original": source.as_uri() + "#page=" + str(number),
                                       "source": source.name, "bounds": rects})
    return count


def render(target, data, docs, name):
    count = add_pages([row for group in data["runs"] for row in group["cases"]], docs, target)
    template = Path(__file__).with_name("viewer.html").read_text("utf8")
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    page = template.replace("@@TITLE@@", data["title"]).replace("@@DATA@@", encoded)
    (target / name).write_text(page, encoding="utf8")
    print(name, count, "source pages", flush=True)


def report(path, runs, scores, directions, timing, output):
    output.mkdir(parents=True, exist_ok=True)
    docs = load(path / "bank.json")["pdf_by_sha256"]
    grades = load(scores)
    manual = load(directions)
    times = load(timing)
    check(digest(path / "windows.json") == grades["windows_sha256"] == times["windows_sha256"],
          "Different candidate freeze")
    pre = {r["key"]: r for r in times["measurements"]}
    data = {"mode": "benchmark", "title": "五标签基线对照", "runs": [],
            "front_ms": round(median(t["ms"]["total"] for t in pre.values())),
            "unique": grades["unique_pdf_locations"], "freeze": grades["windows_sha256"]}
    metrics = []
    for name, run in grades["runs"].items():
        folder = runs / name
        seal = load(folder / "complete.json", run["seal"])
        check(digest(folder / "records.jsonl") == seal["records_sha256"], "Transcript changed")
        logs = map(json.loads, (folder / "records.jsonl").read_text("utf8").splitlines())
        cases, aligned = [], []
        for row, score in zip(logs, run["details"], strict=True):
            key = row["key"]
            check(score["key"] == key and key in pre, "Different questions")
            review = manual["items"].get(key.split("/")[-1]) if score["answerable"] else None
            expected = review["expected"] if review else []
            if score["answerable"]:
                check(len(expected) == len(score["labels"]), "Review missing a subquestion")
            valid = score["strict"] and expected == score["labels"]
            if valid:
                aligned.append(key)
            cases.append({"key": key, "card": row["card"], "stats": score, "check": review,
                          "aligned": valid, "front_ms": pre[key]["ms"]["total"],
                          "packing_ms": pre[key]["pack_ms"][str(run["context"])],
                          "tokens": [[c["prompt_tokens"], c["output_tokens"]] for c in row["calls"]]})
        summary = {**run["summary"], "aligned": len(aligned)}
        data["runs"].append({"name": name, "summary": summary, "cases": cases})
        metrics.append({"name": name, "summary": summary, "direction_matches": aligned,
                        "directions_sha256": digest(directions), "model": run["model"],
                        "per_domain": run["by_domain"]})
    save(output / "comparison.json", {"scores_sha256": digest(scores), "windows_sha256": data["freeze"],
                                     "median_retrieval_ms": data["front_ms"],
                                     "timing_sha256": digest(timing), "runs": metrics})
    with (output / "comparison.csv").open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["模型与窗口", "可答", "原严格答全", "另过方向复核", "卡片引齐", "已引点", "应引点",
                         "反例误完整", "反例", "删证误完整", "删证", "可答题漏引却判完整", "命中页高亮",
                         "引用", "核对中位毫秒", "核对P95毫秒", "核对平均毫秒", "调用", "问数", "拒收判定项"])
        for entry in metrics:
            s = entry["summary"]
            c = s["coverage"]["cited"]
            writer.writerow([entry["name"], s["answerable"], s["strict"], s["aligned"], c["all"], c["points"],
                             s["needed"], s["false_controls"], s["controls"], s["false_cuts"], s["cuts"],
                             s["incomplete_marked_complete"], s["quote_highlighted"], s["quote_count"],
                             s["median_ms"], s["p95_ms"], s["mean_ms"], s["calls"], s["questions"], s["invalid"]])
    render(output, data, docs, "baseline.html")


def live_view(card_file, output):
    result = load(card_file)
    data = {"mode": "live", "title": "离线依据卡", "runs": [
        {"name": result["model"]["name"], "cases": [{"key": "当前查询", "card": result["card"]}]}]}
    render(output, data, result["pdf_by_sha256"], "result.html")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    compare = sub.add_parser("compare")
    for arg in ("path", "runs", "scores", "directions", "timing", "output"):
        compare.add_argument(arg, type=Path)
    live = sub.add_parser("live")
    live.add_argument("card_file", type=Path)
    live.add_argument("output", type=Path)
    params = vars(parser.parse_args())
    task = report if params.pop("command") == "compare" else live_view
    task(**params)
