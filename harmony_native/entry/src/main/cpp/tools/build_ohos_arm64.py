#!/usr/bin/env python3
"""Cross-compile the ls NAPI shared library for OpenHarmony arm64-v8a with the OHOS NDK.

Drives the OHOS CMake + Ninja toolchain from the DevEco SDK. Produces liblsllama.so
linked against the system NAPI runtime (libace_napi.z.so from the NDK sysroot).
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

CPP_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SDK_ROOT = os.environ.get("OHOS_SDK_ROOT")


def main() -> int:
    ap = argparse.ArgumentParser(description="Cross-compile liblsllama.so for OHOS.")
    ap.add_argument("--sdk_root", default=DEFAULT_SDK_ROOT, help="OpenHarmony SDK root")
    ap.add_argument("--abi", default="arm64-v8a", help="target ABI")
    ap.add_argument("--build_dir", default=str(CPP_ROOT / "build-ohos-arm64"), help="build directory")
    ap.add_argument("--with_llama", action="store_true", help="enable the real llama.cpp backend")
    ap.add_argument("--build_type", default="Release", help="CMake build type")
    ap.add_argument("--clean", action="store_true", help="remove build dir before configuring")
    args = ap.parse_args()

    if not args.sdk_root:
        ap.error("Set OHOS_SDK_ROOT or pass --sdk_root")
    sdk = Path(args.sdk_root)
    cmake = sdk / "native" / "build-tools" / "cmake" / "bin" / "cmake.exe"
    ninja = sdk / "native" / "build-tools" / "cmake" / "bin" / "ninja.exe"
    toolchain = sdk / "native" / "build" / "cmake" / "ohos.toolchain.cmake"
    for required in (cmake, ninja, toolchain):
        if not required.exists():
            print(f"ERROR missing tool: {required}")
            return 2

    build_dir = Path(args.build_dir)
    if args.clean and build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)

    configure_cmd = [
        str(cmake), "-G", "Ninja",
        f"-DCMAKE_TOOLCHAIN_FILE={toolchain}",
        f"-DOHOS_ARCH={args.abi}",
        "-DOHOS_STL=c++_shared",
        f"-DCMAKE_MAKE_PROGRAM={ninja}",
        f"-DCMAKE_BUILD_TYPE={args.build_type}",
        f"-DLS_WITH_LLAMA_BACKEND={'ON' if args.with_llama else 'OFF'}",
        "-S", str(CPP_ROOT), "-B", str(build_dir),
    ]
    print("CONFIGURE:", " ".join(configure_cmd))
    rc = subprocess.run(configure_cmd).returncode
    if rc != 0:
        print("CONFIGURE FAILED rc=", rc)
        return rc

    build_cmd = [str(cmake), "--build", str(build_dir), "--target", "lsllama", "-j"]
    print("BUILD:", " ".join(build_cmd))
    rc = subprocess.run(build_cmd).returncode
    if rc != 0:
        print("BUILD FAILED rc=", rc)
        return rc

    artifacts = sorted(build_dir.rglob("liblsllama.so"))
    print("ARTIFACTS:")
    for a in artifacts:
        print("  ", a, a.stat().st_size, "bytes")
    return 0 if artifacts else 3


if __name__ == "__main__":
    sys.exit(main())