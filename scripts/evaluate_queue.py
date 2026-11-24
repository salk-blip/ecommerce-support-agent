"""Measure the durable worker on isolated synthetic refund jobs."""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient
from commerce.automation import Automation, SimulatedPayment, Stock
from commerce.models import Actor, CaseDraft, OrderDraft, ProductDraft
from commerce.repository import Repository
from commerce.worker import poll_once
from commerce_simulator import Simulator, create_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=40, choices=range(1, 201))
    parser.add_argument("--output", type=Path, default=ROOT / "reports/queue-evaluation.json")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="queue-evaluation-") as directory:
        path = Path(directory)
        repo = Repository(path / "business.db", 15, Automation(True))
        repo.initialize()
        ops, buyer = Actor(username="queueops", role="admin"), Actor(username="queuebuyer", role="user")
        repo.save_product(ProductDraft(sku="TEST-M", name="队列测试商品", category="服饰", price_cents=100), ops)
        repo.demo_stock(Stock(sku="TEST-M", family="TEST", available=1000))
        with TestClient(create_app(Simulator(path / "provider.db", 0), "isolated-queue", step_seconds=0)) as http:
            http.headers["X-Simulator-Key"] = "isolated-queue"
            for _ in range(args.jobs):
                order = repo.create_order(OrderDraft(owner=buyer.username, items=[{"sku":"TEST-M", "quantity":1}]), ops, uuid4().hex)
                payment = SimulatedPayment(order_id=order.id, reference="SIM-"+order.id, amount_cents=100)
                http.put("/payments", json=payment.model_dump()).raise_for_status()
                repo.demo_payment(payment, ops)
                repo.create_case(CaseDraft(order_id=order.id, sku="TEST-M", kind="refund", reason="隔离队列评测"), uuid4().hex, buyer)
            before = repo.queue_metrics()
            started = perf_counter()
            polls = 0
            while polls < args.jobs * 5 and poll_once(repo, http, interval=0):
                polls += 1
            elapsed = perf_counter() - started
            after = repo.queue_metrics()
            completed = sum(row["count"] for row in after["provider_jobs"] if row["status"] == "done")
            result = dict(jobs=args.jobs, completed=completed, polls=polls, elapsed_seconds=round(elapsed, 3),
                          jobs_per_second=round(completed / elapsed, 2), before=before, after=after,
                          limitation="本地 SQLite 和零延迟模拟支付，仅测持久队列基本吞吐，不能代表线上服务容量")
            assert completed == args.jobs
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
