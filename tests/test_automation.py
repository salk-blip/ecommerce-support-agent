from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from commerce.automation import Automation, ProviderEvent, SimulatedPayment, Stock, signature
from commerce.models import Actor, CaseDraft, OrderDraft, ProductDraft, TrackingDraft, OrderEvent
from commerce.repository import BusinessError, Repository
from commerce.worker import poll_once
from commerce_service import create_app
from commerce_simulator import Simulator, create_app as provider_app


OPS = Actor(username="auto-ops", role="admin")
BUYER = Actor(username="auto-buyer", role="user")
CALLBACK = "isolated-callback-test-secret"


@pytest.fixture
def local():
    with TemporaryDirectory(prefix="after-sales-test-") as directory:
        path = Path(directory)
        repo = Repository(path / "business.db", 15, Automation(True))
        provider = Simulator(path / "provider.db", 0)
        with TestClient(create_app(repo, "local-service", callback_secret=CALLBACK)) as business:
            with TestClient(provider_app(provider, "local-provider", step_seconds=0)) as upstream:
                upstream.headers["X-Simulator-Key"] = "local-provider"
                yield repo, business, upstream


def create_case(repo, upstream, kind, *, bind_payment=True, stock=5, codes=("ITEM-M",)):
    for sku in (*codes, "ITEM-L"):
        repo.save_product(ProductDraft(sku=sku, name=sku, category="服饰", price_cents=2500), OPS)
        repo.demo_stock(Stock(sku=sku, family="ITEM", available=max(stock, 1) if sku in codes else stock))
    data = OrderDraft(owner=BUYER.username, items=[{"sku": sku, "quantity": 1} for sku in codes])
    order = repo.create_order(data, OPS, uuid4().hex)
    if bind_payment:
        pay = SimulatedPayment(order_id=order.id, reference=f"SIM-{order.id}", amount_cents=order.total_cents)
        upstream.put("/payments", json=pay.model_dump()).raise_for_status()
        repo.demo_payment(pay, OPS)
    if kind != "refund":
        repo.order_event(order.id, OrderEvent(action="pick", expected_version=order.version), OPS)
        for step in ("shipped", "in_transit", "delivered"):
            repo.add_tracking(order.id, TrackingDraft(carrier="test", tracking_number="TRACK-OUT", status=step), OPS)
    draft = CaseDraft(order_id=order.id, sku=codes[0], kind=kind, reason="隔离测试样本",
                      replacement_sku="ITEM-L" if kind == "exchange" else None)
    key = uuid4().hex
    return order, draft, key, repo.create_case(draft, key, BUYER)


@pytest.mark.parametrize(("kind", "final"), [("refund", "refunded"), ("return_refund", "refunded"), ("exchange", "exchanged")])
def test_automatic_paths_and_idempotency(local, kind, final):
    repo, _, upstream = local
    order, draft, key, case = create_case(repo, upstream, kind)
    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(lambda _: repo.create_case(draft, key, BUYER).id, range(30)))
    assert set(outcomes) == {case.id}
    if kind == "refund":
        tracking = TrackingDraft(carrier="test", tracking_number="TRACK-OUT", status="shipped")
        with pytest.raises(BusinessError, match="关闭履约"):
            repo.add_tracking(order.id, tracking, OPS)
    for _ in range(4):
        poll_once(repo, upstream, interval=0)
    actual = repo.case(case.id, BUYER)
    assert actual.status == final and actual.automation_stage == "completed"
    assert (actual.return_tracking is not None) == (kind != "refund")
    if kind == "refund":
        assert repo.order(order.id, BUYER).fulfillment == "closed"
    if kind == "exchange":
        assert actual.reference and actual.replacement_sku == "ITEM-L"
    with repo.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM provider_jobs WHERE case_id=? AND status='done'",
                            (case.id,)).fetchone()[0] == (1 if kind == "refund" else 2)
    actions = [row["action"] for row in repo.audit(case.id)]
    assert actions.count("provider_refunded" if final == "refunded" else "provider_sent") == 1
    assert [step.action for step in actual.timeline] == actions


@pytest.mark.parametrize(("kind", "payment", "stock", "codes", "expected"), [
    ("refund", False, 5, ("ITEM-M",), "原支付"),
    ("refund", True, 5, ("ITEM-M", "ITEM-X"), "多商品"),
    ("exchange", True, 0, ("ITEM-M",), "缺货"),
])
def test_exception_is_visible_to_operations(local, kind, payment, stock, codes, expected):
    repo, _, upstream = local
    _, _, _, case = create_case(repo, upstream, kind, bind_payment=payment, stock=stock, codes=codes)
    assert case.status == "submitted" and case.automation_stage == "manual_review"
    assert expected in repo.case(case.id, OPS).exception_reason
    assert expected not in case.exception_reason
    assert not poll_once(repo, upstream)


def callback(business, event, *, valid=True, offset=0):
    body = event.model_dump_json().encode()
    ts = str(int(time()) + offset)
    return business.post("/internal/v1/provider-events", content=body, headers={
        "X-Event-Time": ts, "X-Event-Signature": signature(CALLBACK, ts, body) if valid else "forged",
    })


def test_callbacks_reject_bad_signatures_and_out_of_order_events(local):
    repo, business, upstream = local
    _, _, _, case = create_case(repo, upstream, "exchange")
    op, _ = repo.next_job()
    events = [ProviderEvent.model_validate(item) for item in upstream.put(
        f"/operations/{op.id}", json=op.model_dump(),
    ).raise_for_status().json()]
    label, received, inspection = events
    assert callback(business, label, valid=False).status_code == 401
    assert callback(business, label, offset=-301).status_code == 401
    assert callback(business, inspection).status_code == 409
    assert callback(business, label).json() == {"applied": True}
    assert callback(business, label).json() == {"applied": False}
    assert callback(business, received).json() == {"applied": True}
    failed = inspection.model_copy(update={"event_id": "quality-failed", "state": "inspection_failed"})
    assert callback(business, failed).json() == {"applied": True}
    assert callback(business, inspection).status_code == 409
    assert repo.case(case.id, OPS).automation_stage == "manual_review"
    with repo.connection() as conn:
        assert conn.execute("SELECT on_hand-reserved FROM sku_inventory WHERE sku='ITEM-L'").fetchone()[0] == 5


def test_lost_provider_reply_reconciles_after_restart_and_pause(local):
    repo, _, upstream = local
    _, _, _, case = create_case(repo, upstream, "refund")

    class LostReply:
        def get(self, *args, **kwargs):
            return upstream.get(*args, **kwargs)

        def put(self, *args, **kwargs):
            upstream.put(*args, **kwargs).raise_for_status()
            raise httpx.ReadTimeout("synthetic dropped response")

    assert poll_once(repo, LostReply(), interval=0)
    assert repo.case(case.id, OPS).reconciliation_pending
    restarted = Repository(repo.path, 15)
    restarted.initialize()
    assert poll_once(restarted, upstream, interval=0)
    assert restarted.case(case.id, BUYER).status == "refunded"
    assert not poll_once(restarted, upstream)
