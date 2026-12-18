"""本地离线检查入口：运行 unittest（真实库读取 + Mock 六场景 + 词流一致性），并写本地报告（不触碰 reports/）。"""
import json
import os
import sys
import time
import unittest

sys.stdout.reconfigure(encoding="utf-8")

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE_DIR = os.path.join(HERE, "fixtures")
os.makedirs(FIXTURE_DIR, exist_ok=True)

loader = unittest.TestLoader()
suite = loader.discover(HERE, pattern="test_*.py", top_level_dir=HERE)
started = time.time()
result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
duration = round(time.time() - started, 3)

failures = [{"test": test.id(), "traceback": tb} for test, tb in result.failures]
errors = [{"test": test.id(), "traceback": tb} for test, tb in result.errors]
skipped = [{"test": test.id(), "reason": reason} for test, reason in result.skipped]
payload = {
    "generated_at": __import__("datetime").datetime.now().astimezone().isoformat(),
    "total": result.testsRun,
    "passed": result.testsRun - len(failures) - len(errors) - len(skipped),
    "skipped": skipped,
    "failures": failures,
    "errors": errors,
    "success": result.wasSuccessful(),
    "duration_sec": duration,
}
report_path = os.path.join(FIXTURE_DIR, "local_checks_report.json")
with open(report_path, "w", encoding="utf-8") as handle:
    json.dump(payload, handle, ensure_ascii=False, indent=2)
print("REPORT", report_path)
print("SUMMARY", json.dumps({k: payload[k] for k in ("total", "passed", "skipped", "success")}, ensure_ascii=False))
sys.exit(0 if result.wasSuccessful() else 1)