"""Run the regular CLI while prohibiting non-loopback Python socket connections.

Run from the repo root: python -m v2_pipeline.manual_library.verification.offline_cli [CLI args].
Evidence of this process's connections is written to stderr independently of stdout.
"""
import ipaddress
import json
import sys
import time
from collections import Counter


def main():
    endpoints = Counter()

    def check(event, args):
        if event != "socket.connect":
            return
        endpoint = args[1]
        if not isinstance(endpoint, tuple) or not ipaddress.ip_address(endpoint[0]).is_loopback:
            raise RuntimeError("离线验证拒绝外部连接")
        endpoints[f"{endpoint[0]}:{endpoint[1]}"] += 1

    sys.addaudithook(check)
    from ..__main__ import main as run
    start = time.perf_counter()
    try:
        return run()
    finally:
        print(json.dumps({"python_socket_connections": dict(endpoints),
                          "elapsed_seconds": round(time.perf_counter() - start, 3)}), file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
