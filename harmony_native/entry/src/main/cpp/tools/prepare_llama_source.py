#!/usr/bin/env python3
"""Fetch and pin the public llama.cpp source used by the native backend.

Clones a specific tag (default b12835) and records the resolved commit into
LLAMA_SOURCE_LOCK.json so builds are reproducible. The source tree itself lives
under third_party/ and is git-ignored (weights/third-party sources are not committed).
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

CPP_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TAG = "b12835"
DEFAULT_REPO = "https://github.com/ggml-org/llama.cpp"


def main() -> int:
    ap = argparse.ArgumentParser(description="Fetch and pin llama.cpp source.")
    ap.add_argument("--tag", default=DEFAULT_TAG, help="llama.cpp release tag to pin")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="llama.cpp git URL")
    ap.add_argument("--dest", default=str(CPP_ROOT / "third_party" / "llama.cpp"), help="checkout dir")
    args = ap.parse_args()

    dest = Path(args.dest)
    if (dest / ".git").exists():
        print(f"source already present: {dest}")
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        rc = subprocess.run(["git", "clone", "--depth", "1", "--branch", args.tag,
                             args.repo, str(dest)]).returncode
        if rc != 0:
            print("clone failed rc=", rc)
            return rc
        subprocess.run(["git", "-C", str(dest), "config", "core.longpaths", "true"])
        subprocess.run(["git", "-C", str(dest), "restore", "--source=HEAD", "--", "."])

    commit = subprocess.check_output(["git", "-C", str(dest), "rev-parse", "HEAD"]).decode().strip()
    lock = {"repo": args.repo, "tag": args.tag, "commit": commit}
    lock_path = CPP_ROOT / "LLAMA_SOURCE_LOCK.json"
    lock_path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(lock, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())