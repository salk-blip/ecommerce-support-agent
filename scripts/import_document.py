"""Convert an approved Markdown/text document into knowledge JSONL."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from commerce.documents import chunk_document
from commerce.catalog import load
from commerce.vectors import atomic_write


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--category", required=True)
    parser.add_argument("--merchant", default="")
    parser.add_argument("--channel", default="")
    parser.add_argument("--policy-version", default="")
    parser.add_argument("--max-chars", type=int, default=600)
    parser.add_argument("--overlap", type=int, default=80)
    args = parser.parse_args()
    if args.source.resolve() == args.output.resolve():
        parser.error("输出文件不能覆盖源文档")
    records = chunk_document(args.source, category=args.category, merchant=args.merchant, channel=args.channel,
                             policy_version=args.policy_version, max_chars=args.max_chars, overlap=args.overlap)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # Validate before replacing an existing output.
    pending = args.output.with_name(args.output.name + ".pending.jsonl")
    try:
        atomic_write(pending, ("\n".join(json.dumps(row, ensure_ascii=False) for row in records) + "\n").encode())
        articles, _ = load(pending)
        atomic_write(args.output, pending.read_bytes())
    finally:
        pending.unlink(missing_ok=True)
    print(json.dumps({"chunks": len(articles), "output": str(args.output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
