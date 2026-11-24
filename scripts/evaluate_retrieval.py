"""Compare hybrid recall with an optional independent reranker on frozen cases."""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / "model_evaluation/retrieval629.jsonl")
    parser.add_argument("--cases", type=Path, default=ROOT / "model_evaluation/retrieval173.json")
    parser.add_argument("--cache", type=Path, default=ROOT / "data-vector/models")
    parser.add_argument("--reranker", type=Path, default=ROOT / "data-vector/reranker")
    parser.add_argument("--output", type=Path, default=ROOT / "reports/retrieval-comparison.json")
    args = parser.parse_args()
    import chromadb
    from chromadb.config import Settings
    from commerce import vectors
    from commerce.knowledge import Knowledge
    from commerce.reranking import CrossEncoder
    from commerce.cache import TTLCache
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    os.environ.update(HF_HUB_OFFLINE="1", COMMERCE_CACHE_SIZE="0")
    os.environ.pop("COMMERCE_RERANKER_PATH", None)
    with TemporaryDirectory() as temporary:
        client = chromadb.EphemeralClient(settings=Settings(anonymized_telemetry=False))
        vectors.build(args.source, Path(temporary), client, vectors.embedder(args.cache, offline=True))
        vectors.connect = lambda url: client
        os.environ.update(COMMERCE_KNOWLEDGE_MANIFEST=str(Path(temporary) / "current.json"),
                          COMMERCE_CHROMA_URL="http://localhost", COMMERCE_EMBED_CACHE=str(args.cache))
        index = Knowledge(mode="hybrid")
        index.match(cases[0]["question"], model=False)
        encoder = CrossEncoder(args.reranker)
        encoder.rank("退货运费", index.articles[:2])
        results = {"metadata": {"corpus_version": index.version, "cases": len(cases),
                                "reranker": "Xenova/bge-reranker-base (quantized ONNX)", "model_calls": 0}}
        for label, reranker in (("hybrid", None), ("hybrid_reranker", encoder)):
            index.reranker = reranker
            rows = []
            for case in cases:
                start = perf_counter()
                match = index.match(case["question"], model=False)
                actual = match[0].id if match else None
                rows.append(dict(case, actual=actual, correct=actual == case["expected"],
                                 duration_ms=round((perf_counter() - start) * 1000, 3)))
            times = sorted(row["duration_ms"] for row in rows)
            results[label] = dict(correct=sum(row["correct"] for row in rows), total=len(rows),
                                  p50_ms=median(times), p95_ms=times[int(.95*(len(times)-1))], rows=rows)
        index.reranker = None
        index.cache = TTLCache(128, 60)
        cache_times = []
        for case in cases[:20] * 3:
            start = perf_counter()
            index.match(case["question"], model=False)
            cache_times.append((perf_counter() - start) * 1000)
        results["cache_workload"] = dict(requests=60, unique_questions=20, cold_p50_ms=median(cache_times[:20]),
                                         warm_p50_ms=median(cache_times[20:]))
        assert index.vector_errors == 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k:{key:v for key,v in value.items() if key != "rows"} for k,value in results.items()}))


if __name__ == "__main__":
    main()
