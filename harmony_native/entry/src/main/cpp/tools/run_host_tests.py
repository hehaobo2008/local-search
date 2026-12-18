#!/usr/bin/env python3
"""Build and run host unit tests for the ls native core (mock backend, no NAPI/llama.cpp).

Uses the host C++ toolchain only. Verifies engine contract, JSON/GBNF structural
validation, cancellation, truncation and lifecycle without any device or model.
"""
import argparse
import os
import subprocess
import sys
from pathlib import Path

CPP_ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser(description="Build and run host unit tests (mock backend).")
    ap.add_argument("--cxx", default=os.environ.get("CXX", "g++"), help="host C++ compiler")
    ap.add_argument("--build_dir", default=str(CPP_ROOT / "build-host"), help="output directory")
    args = ap.parse_args()

    build_dir = Path(args.build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)
    exe_name = "ls_mock_tests.exe" if os.name == "nt" else "ls_mock_tests"
    exe = build_dir / exe_name

    sources = [
        CPP_ROOT / "tests" / "test_mock_engine.cpp",
        CPP_ROOT / "src" / "ls_text_util.cpp",
        CPP_ROOT / "src" / "ls_mock_engine.cpp",
        CPP_ROOT / "src" / "ls_engine_factory.cpp",
    ]
    compile_cmd = [
        args.cxx, "-std=c++17", "-O2", "-g",
        "-DLS_WITH_LLAMA_BACKEND=0",
        "-I", str(CPP_ROOT / "include"),
        "-I", str(CPP_ROOT / "src"),
        "-o", str(exe),
    ] + [str(s) for s in sources]

    print("COMPILE:", " ".join(compile_cmd))
    rc = subprocess.run(compile_cmd).returncode
    if rc != 0:
        print("COMPILE FAILED rc=", rc)
        return rc

    print("RUN:", exe)
    return subprocess.run([str(exe)]).returncode


if __name__ == "__main__":
    sys.exit(main())