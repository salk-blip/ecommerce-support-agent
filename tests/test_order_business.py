from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import os

import pytest
from fastapi.testclient import TestClient

from commerce.automation import Automation, ProviderEvent, SimulatedPayment
from commerce.models import Actor, OrderChange, OrderDraft, OrderEvent, ProductDraft, ShippingAddress, StockAdjustment, TrackingDraft
from commerce.repository import BusinessError, Repository
from commerce.worker import poll_once
from commerce_simulator import Simulator, create_app


OPS = Actor(username="lifecycle-ops", role="admin")
BUYER = Actor(username="lifecycle-buyer", role="user")
ADDRESS = ShippingAddress(recipient="测试收件人", phone="13800000000", province="四川", city="成都",
                          district="武侯区", detail="测试路十号")


@pytest.fixture
def repo():
    with TemporaryDirectory(prefix="order-business-test-") as directory:
        location = Path(directory) / "commerce.db"
        url = os.getenv("ORDER_TEST_MYSQL_URL")
        schema = None
        if url:
            from sqlalchemy.engine import make_url
            from mysql_storage import engine_for
            schema = "order_test_" + uuid4().hex
            with engine_for(url).begin() as conn:
                conn.exec_driver_sql(f"CREATE DATABASE {schema} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin")
            location = make_url(url).set(database=schema).render_as_string(hide_password=False)
        repo = Repository(location, 15, Automation(True))
        repo.initialize()
        for sku in ("SHIRT-M", "SHIRT-L"):
            repo.save_product(ProductDraft(sku=sku, spu="SHIRT", name=sku, category="服饰", price_cents=9900), OPS)
            repo.adjust_stock(sku, StockAdjustment(on_hand=10, expected_version=0, reason="测试期初"), OPS, uuid4().hex)
        try:
            yield repo
        finally:
            if schema:
                engine_for(location).dispose()
                with engine_for(url).begin() as conn:
                    conn.exec_driver_sql(f"DROP DATABASE {schema}")


def create(repo, *, multi=False):
    items = [{"sku": "SHIRT-M", "quantity": 1}]
    if multi:
        items.append({"sku": "SHIRT-L", "quantity": 2})
    return repo.create_order(OrderDraft(owner=BUYER.username, items=items), OPS, uuid4().hex)


def test_address_spec_idempotency_and_version(repo):
    order = create(repo)
    draft = OrderChange(action="address", expected_version=order.version, address=ADDRESS)
    summary = repo.change_summary(order.id, draft, BUYER)
    assert ADDRESS.phone not in summary and ADDRESS.detail not in summary
    key = uuid4().hex
    changed = repo.change_order(order.id, draft, BUYER, key)
    assert changed.address == ADDRESS
    assert repo.change_order(order.id, draft, BUYER, key).version == changed.version
    with pytest.raises(BusinessError, match="已更新"):
        repo.change_order(order.id, draft, BUYER, uuid4().hex)
    with pytest.raises(BusinessError, match="没有找到"):
        repo.change_order(order.id, draft, Actor(username="other-buyer", role="user"), uuid4().hex)
    changed = repo.change_order(order.id, OrderChange(action="spec", expected_version=changed.version,
                              sku="SHIRT-M", target_sku="SHIRT-L"), BUYER, uuid4().hex)
    assert changed.items[0].sku == "SHIRT-L"
    products = {p.sku: p for p in repo.products()}
    assert products["SHIRT-M"].reserved == 0 and products["SHIRT-L"].reserved == 1
    repo.initialize()
    assert repo.order(order.id, BUYER).address == ADDRESS
    assert {p.sku: p for p in repo.products()}["SHIRT-L"].reserved == 1


def test_inventory_last_item_and_shipping_change_race(repo):
    repo.adjust_stock("SHIRT-M", StockAdjustment(on_hand=1, expected_version=1, reason="测试最后一件"), OPS, uuid4().hex)

    def attempt(_):
        try:
            return create(repo)
        except BusinessError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        records = [r for r in pool.map(attempt, range(8)) if r]
    assert len(records) == 1
    order = records[0]

    def pick():
        try:
            return repo.order_event(order.id, OrderEvent(action="pick", expected_version=order.version), OPS)
        except BusinessError:
            return None

    def change():
        try:
            return repo.change_order(order.id, OrderChange(action="address", expected_version=order.version,
                                    address=ADDRESS), BUYER, uuid4().hex)
        except BusinessError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(pick), pool.submit(change)]
        assert sum(f.result() is not None for f in futures) == 1
    current = repo.order(order.id, BUYER)
    if current.fulfillment_stage == "pending":
        repo.order_event(order.id, OrderEvent(action="pick", expected_version=current.version), OPS)
    for state in ("shipped", "in_transit", "delivered"):
        current = repo.add_tracking(order.id, TrackingDraft(carrier="测试", tracking_number="SHIP-TEST", status=state), OPS)
    assert {p.sku: p for p in repo.products()}["SHIRT-M"].on_hand == 0
    assert {p.sku: p for p in repo.products()}["SHIRT-M"].reserved == 0
    with pytest.raises(BusinessError):
        repo.add_tracking(order.id, TrackingDraft(carrier="测试", tracking_number="SHIP-TEST", status="shipped"), OPS)
    assert repo.order_event(order.id, OrderEvent(action="complete", expected_version=current.version), OPS).status == "completed"


def test_full_order_cancel_callback_duplicates_and_recovery(repo):
    order = create(repo, multi=True)
    payment = SimulatedPayment(order_id=order.id, reference="PAY-" + order.id, amount_cents=order.total_cents)
    repo.demo_payment(payment, OPS)
    draft = OrderChange(action="cancel", expected_version=order.version)
    key = uuid4().hex
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: repo.change_order(order.id, draft, BUYER, key), range(8)))
    assert all(r.fulfillment_stage == "held" for r in results)
    with pytest.raises(BusinessError):
        repo.order_event(order.id, OrderEvent(action="pick", expected_version=results[0].version), OPS)
    with TemporaryDirectory() as directory:
        provider = Simulator(Path(directory) / "provider.db", 0)
        with TestClient(create_app(provider, "provider-key", step_seconds=0)) as http:
            http.headers["X-Simulator-Key"] = "provider-key"
            http.put("/payments", json=payment.model_dump()).raise_for_status()
            # A response can be lost after the provider commits; reconciliation retrieves the same operation.
            assert poll_once(repo, http)
            repo.initialize()
            current = repo.order(order.id, BUYER)
            assert current.status == "cancelled" and current.cancellation_status == "completed"
            assert all(p.reserved == 0 and p.on_hand == 10 for p in repo.products())
            with repo.connection() as conn:
                row = conn.execute("SELECT payload FROM order_cancellations WHERE order_id=?", (order.id,)).fetchone()
            import json
            from commerce.automation import ProviderOperation
            operation = ProviderOperation.model_validate(json.loads(row["payload"]))
            events = http.get("/operations/" + operation.id).json()
            assert repo.provider_event(ProviderEvent.model_validate(events[0])) is False
            assert repo.change_operation(key, BUYER).status == "cancelled"


def test_cancel_unknown_and_manual_recovery(repo):
    order = create(repo)
    repo.change_order(order.id, OrderChange(action="cancel", expected_version=order.version), BUYER, uuid4().hex)
    held = repo.order(order.id, BUYER)
    assert held.cancellation_status == "manual_review" and held.fulfillment_stage == "held"
    repo.order_event(order.id, OrderEvent(action="abort_cancel", expected_version=held.version,
                     note="核实未发送支付请求"), OPS)
    current = repo.order(order.id, BUYER)
    assert current.fulfillment_stage == "pending"
    repo.demo_payment(SimulatedPayment(order_id=order.id, reference="PAY-" + order.id, amount_cents=order.total_cents), OPS)
    repo.change_order(order.id, OrderChange(action="cancel", expected_version=current.version), BUYER, uuid4().hex)
    operation, _ = repo.next_job()
    repo.defer_job(operation, 0, uncertain=True)
    current = repo.order(order.id, BUYER)
    with pytest.raises(BusinessError):
        repo.order_event(order.id, OrderEvent(action="abort_cancel", expected_version=current.version, note="未知结果不能撤销"), OPS)
    assert current.fulfillment_stage == "held"


def test_legacy_inventory_requires_explicit_adoption(repo):
    with repo.connection(write=True) as conn:
        conn.execute("INSERT INTO orders VALUES('OD-LEGACY001',?,'paid','2026-11-20T00:00:00+00:00',NULL)", (BUYER.username,))
        conn.execute("INSERT INTO order_items VALUES('OD-LEGACY001','SHIRT-M','旧单',9900,1)")
    repo.initialize()
    order = repo.order("OD-LEGACY001", BUYER)
    assert not order.inventory_managed and "spec" not in order.allowed_actions
    adopted = repo.order_event(order.id, OrderEvent(action="adopt_stock", expected_version=order.version,
                               note="确认期初包含旧单"), OPS)
    assert adopted.inventory_managed and "spec" in adopted.allowed_actions
    with pytest.raises(BusinessError):
        repo.order_event(order.id, OrderEvent(action="adopt_stock", expected_version=adopted.version), OPS)


def test_spec_rejection_leaves_original_stock_and_order_unchanged(repo):
    order = create(repo)
    repo.adjust_stock("SHIRT-L", StockAdjustment(on_hand=0, expected_version=1, reason="目标已售完"), OPS, uuid4().hex)
    draft = OrderChange(action="spec", expected_version=order.version, sku="SHIRT-M", target_sku="SHIRT-L")
    with pytest.raises(BusinessError, match="库存不足"):
        repo.change_order(order.id, draft, BUYER, uuid4().hex)
    assert repo.order(order.id, BUYER).items[0].sku == "SHIRT-M"
    assert {p.sku: p for p in repo.products()}["SHIRT-M"].reserved == 1


def test_definitive_cancel_failure_can_be_retried(repo):
    order = create(repo)
    payment = SimulatedPayment(order_id=order.id, reference="PAY-" + order.id, amount_cents=order.total_cents)
    repo.demo_payment(payment, OPS)
    repo.change_order(order.id, OrderChange(action="cancel", expected_version=order.version), BUYER, uuid4().hex)
    operation, _ = repo.next_job()
    failed = ProviderEvent(event_id="FAIL-" + operation.case_id, operation=operation, state="failed", reference="REJECTED")
    assert repo.provider_event(failed)
    current = repo.order(order.id, BUYER)
    assert current.cancellation_status == "manual_review" and current.fulfillment_stage == "held"
    retried = repo.order_event(order.id, OrderEvent(action="retry_cancel", expected_version=current.version,
                               note="核实后重新提交"), OPS)
    assert retried.cancellation_status == "queued"
    next_operation, _ = repo.next_job()
    assert next_operation.id != operation.id
    repo.provider_event(ProviderEvent(event_id="OK-" + next_operation.case_id, operation=next_operation,
                                     state="refunded", reference="REFUND-CONFIRMED"))
    assert repo.order(order.id, BUYER).status == "cancelled"
    assert all(p.reserved == 0 for p in repo.products())
