"""Independent frozen intent and structured-slot evaluation."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
from time import perf_counter
import hashlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from commerce.planning import plan, needs_classification
from commerce.interpretation import interpret


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=ROOT / "model_evaluation/intent_colloquial.json")
    parser.add_argument("--output", type=Path, default=ROOT / "reports/intent-evaluation.json")
    parser.add_argument("--model", action="store_true", help="启用已配置供应商，逐题调用一次分类模型")
    parser.add_argument("--env", type=Path, help="读取指定 .env，仅在当前评测进程使用")
    args = parser.parse_args()
    if args.env:
        from dotenv import dotenv_values
        for key, value in dotenv_values(args.env).items():
            if (key.startswith("LLM_") or key == "COMMERCE_INTENT_MODEL") and value:
                os.environ[key] = value
    provider, sdk = None, None
    if args.model:
        from commerce.gateway import _model
        sdk, provider = _model()
        if provider is None:
            parser.error("尚未配置模型连接")
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    def evaluate(case):
        start = perf_counter()
        baseline, conflict = plan(case["question"], None)
        hint = None
        if provider and needs_classification(baseline, conflict):
            hint = interpret(provider, case["question"], None)
        turn, _ = plan(case["question"], None, hint)
        slots = case.get("slots", {})
        return dict(case, baseline=baseline.intent, actual=turn.intent,
                    correct=turn.intent == case["intent"], model_result=hint is not None,
                    slots_correct=all(turn.value(key) == value for key, value in slots.items()),
                    duration_ms=round((perf_counter() - start) * 1000, 3))
    try:
        with ThreadPoolExecutor(max_workers=3 if provider else 1) as pool:
            rows = list(pool.map(evaluate, cases))
    finally:
        if sdk:
            sdk.close()
    times = sorted(row["duration_ms"] for row in rows)
    confusion = Counter((row["intent"], row["actual"]) for row in rows)
    result = dict(total=len(rows), baseline_correct=sum(row["baseline"] == row["intent"] for row in rows),
                  correct=sum(row["correct"] for row in rows), model_results=sum(row["model_result"] for row in rows),
                  slot_cases=sum(bool(row.get("slots")) for row in rows),
                  slot_correct=sum(bool(row.get("slots")) and row["slots_correct"] for row in rows),
                  p95_ms=times[int(.95 * (len(times)-1))], rows=rows,
                  confusion=[dict(expected=k[0], actual=k[1], count=v) for k,v in confusion.items()])
    result["cases_sha256"] = hashlib.sha256(args.cases.read_bytes()).hexdigest()
    result["model"] = os.getenv("COMMERCE_INTENT_MODEL") or os.getenv("LLM_MODEL") if provider else None
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k:v for k,v in result.items() if k not in {"rows", "confusion"}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
