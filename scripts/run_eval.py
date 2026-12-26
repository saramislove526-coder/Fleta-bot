"""오프라인 품질 평가(Eval) 실행 스크립트."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from services.eval_suite import run_offline_eval


def main() -> int:
    report = run_offline_eval()
    print(f"Fleta Offline Eval: {report['passed']}/{report['total']} passed")
    for case in report["cases"]:
        mark = "PASS" if case["passed"] else "FAIL"
        print(f"  [{mark}] {case['name']} -> {case['detail']}")
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
