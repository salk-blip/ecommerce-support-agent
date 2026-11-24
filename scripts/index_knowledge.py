"""Validate, build and publish a versioned local Chroma index."""

import argparse
import json
import os
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from commerce.catalog import DEFAULT_CORPUS, load
from commerce.vectors import build, connect, embedder, activate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--output", type=Path, default=ROOT / "data-vector" / "index")
    parser.add_argument("--cache", type=Path, default=ROOT / "data-vector" / "models")
    parser.add_argument("--url", default=os.getenv("COMMERCE_CHROMA_URL", "http://127.0.0.1:18184"))
    parser.add_argument("--batch-size", type=int, default=64, choices=range(1, 257), metavar="1–256")
    parser.add_argument("--check", action="store_true", help="只校验语料，不连接 Chroma")
    parser.add_argument("--offline", action="store_true", help="使用已缓存的模型权重")
    parser.add_argument("--activate", help="校验并切换到一个历史版本，重启 API 后生效")
    parser.add_argument("--list-versions", action="store_true")
    args = parser.parse_args()
    if args.list_versions:
        result = {"versions": [path.stem.removeprefix("manifest-") for path in sorted(args.output.glob("manifest-*.json"))]}
    elif args.activate:
        result = activate(args.output, args.activate, connect(args.url))
    elif args.check:
        articles, duplicates = load(args.source)
        result = {"articles": len(articles), "duplicates_removed": duplicates,
                  "categories": sorted({article.category for article in articles})}
    else:
        result = build(args.source, args.output, connect(args.url), embedder(args.cache, offline=args.offline),
                       batch_size=args.batch_size)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
