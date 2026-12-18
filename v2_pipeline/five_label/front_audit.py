"""Optional independent timing of the shared front end, using temporary snapshot copies."""
import argparse
from contextlib import closing
from pathlib import Path
import shutil
import tempfile
from time import perf_counter

from .budget import Budget, bank
from .live import Catalog, CrossEncoder, ParentReader, retrieve
from .pool import check, digest, load, save


def measure(path, archive, q3, q35, stamp, output):
    plans = load(path / "windows.json", stamp)
    meta = load(path / "bank.json", plans["bank_sha256"])
    source = load(archive / "scores.json", meta["archive"])
    records = bank(path)
    costs = Budget(q3, q35)
    timing, rankers = [], {}
    for st in source["studies"]:
        config, = [p for p in st["inputs"] if p.endswith("-run-seal.json")]
        cfg = load(config, st["inputs"][config])
        name = cfg["ranker"]
        if name not in rankers:
            rankers[name] = CrossEncoder(name)
        parent = ParentReader(cfg["model"]["tokenizer"], rankers[name])
        doc, = cfg["snapshots"]
        with tempfile.TemporaryDirectory(dir=output.parent) as root:
            copy = shutil.copytree(cfg["library"], Path(root) / "snapshot")
            with closing(Catalog(copy)) as catalog:
                check({r["doc_key"]: r["snapshot_id"] for r in catalog.documents()} == cfg["snapshots"],
                      "Wrong snapshot")
                for rec in records:
                    if not rec["key"].startswith(st["study"] + "/"):
                        continue
                    actual, _, t = retrieve(catalog, parent, rec["question"], doc)
                    check({**actual, "key": rec["key"]} == rec, "Different evidence: " + rec["key"])
                    packing = {}
                    for ctx, windows in plans["contexts"].items():
                        start = perf_counter()
                        plan = costs.pack(actual, int(ctx))
                        packing[ctx] = round((perf_counter() - start) * 1000, 3)
                        expected = windows[len(timing)]
                        check(all(plan[k] == expected[k] for k in ("indices", "counts", "max_output")),
                              "Different budget")
                    timing.append({"key": rec["key"], "retrieval_sha256": actual["retrieval_sha256"],
                                   "ms": t, "pack_ms": packing})
                    print(len(timing), rec["key"], t["total"], flush=True)
    check(len(timing) == len(records), "Incomplete timing")
    save(output, {"windows_sha256": stamp, "measurements": timing, "ranker_sha256": {
        name: digest(Path(name) / "model.onnx") for name in rankers}})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("path", "archive", "q3", "q35"):
        parser.add_argument(key, type=Path)
    parser.add_argument("stamp")
    parser.add_argument("output", type=Path)
    measure(**vars(parser.parse_args()))
