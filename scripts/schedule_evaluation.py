"""Run a staged evaluation once a week, with a manual one-shot mode."""

import argparse
import logging
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory


CHINA = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]


def due_week(now):
    local = now.astimezone(CHINA)
    slot = (local - timedelta(days=local.weekday())).replace(hour=3, minute=0, second=0, microsecond=0)
    if local < slot:
        slot -= timedelta(days=7)
    return slot.date().isoformat()


def run(output, week, *, hybrid):
    final = output / week
    if (final / "evaluation.json").is_file() and (final / "evaluation.md").is_file():
        return False
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="evaluating-", dir=output) as stage:
        command = [sys.executable, "-B", str(ROOT / "scripts" / "evaluate.py"), "--output", stage]
        if hybrid:
            command.append("--hybrid")
        subprocess.run(command, check=True, cwd=ROOT)
        final.mkdir(exist_ok=True)
        for name in ("evaluation.json", "evaluation.md"):
            os.replace(Path(stage) / name, final / name)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "weekly-evaluation")
    parser.add_argument("--hybrid", action="store_true")
    parser.add_argument("--once", action="store_true", help="立即执行本周评测，适用于外部调度器或验收")
    args = parser.parse_args()
    while True:
        try:
            run(args.output, due_week(datetime.now(timezone.utc)), hybrid=args.hybrid)
        except subprocess.CalledProcessError:
            if args.once:
                raise
            logging.exception("每周评测失败，稍后再试")
        if args.once:
            return
        time.sleep(60)


if __name__ == "__main__":
    main()
