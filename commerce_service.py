"""Private HTTP service for products, orders, logistics and after-sales records."""

import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event, Thread
from typing import Annotated

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from commerce.models import (
    Actor, AttachmentSelection, Audit, Case, CaseDraft, CaseID, CaseKind, CaseUpdate, Code, Eligibility,
    OperationID, Order, OrderDraft, OrderID, Product, ProductDraft, TrackingDraft,
)
from commerce.repository import BusinessError, Repository
from commerce.models import OrderChange, OrderEvent, StockAdjustment
from commerce.automation import Automation, EventConflict, ProviderEvent, SimulatedPayment, Stock, authentic
from commerce.worker import run as run_automation_worker


def create_app(repo: Repository, service_key: str, *, provider_url=None, provider_key="", callback_secret=""):
    @asynccontextmanager
    async def lifespan(app):
        repo.initialize()
        stop = Event()
        worker = Thread(target=run_automation_worker, args=(repo, provider_url, provider_key, stop), daemon=True)
        if provider_url:
            worker.start()
        try:
            yield
        finally:
            if provider_url:
                stop.set()
                worker.join(timeout=5)

    app = FastAPI(title="电商业务服务", lifespan=lifespan)

    @app.exception_handler(BusinessError)
    async def business_error(request, error):
        return JSONResponse({"error": {"code": error.code, "message": error.message}}, error.status)

    def actor(x_commerce_key: Annotated[str, Header()] = "",
              x_support_user: Annotated[str, Header()] = "",
              x_support_role: Annotated[str, Header()] = ""):
        if not secrets.compare_digest(x_commerce_key.encode(), service_key.encode()):
            raise HTTPException(401, "业务服务身份验证失败")
        try:
            return Actor(username=x_support_user, role=x_support_role)
        except ValidationError:
            raise HTTPException(401, "业务身份无效") from None

    def admin(user: Actor = Depends(actor)):
        if user.role != "admin":
            raise HTTPException(403, "仅运营可操作")
        return user

    prefix = "/internal/v1"

    @app.get(prefix + "/queue-metrics")
    def queue_metrics(user: Actor = Depends(admin)):
        return repo.queue_metrics()

    @app.post(prefix + "/provider-events", include_in_schema=False)
    async def provider_events(request: Request, x_event_time: Annotated[str, Header()] = "",
                              x_event_signature: Annotated[str, Header()] = ""):
        raw = await request.body()
        if len(raw) > 8192 or not authentic(callback_secret, x_event_time, x_event_signature, raw):
            raise HTTPException(401, "供应商事件验签失败")
        try:
            event = ProviderEvent.model_validate_json(raw)
        except ValidationError:
            raise HTTPException(422, "供应商事件格式无效") from None
        from starlette.concurrency import run_in_threadpool
        try:
            changed = await run_in_threadpool(repo.provider_event, event)
        except EventConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"applied": changed}

    @app.put(prefix + "/simulator/payments", include_in_schema=False)
    def simulated_payment(data: SimulatedPayment, user: Actor = Depends(admin)):
        if not repo.automation.enabled:
            raise HTTPException(404, "模拟模式未启用")
        return repo.demo_payment(data, user)

    @app.put(prefix + "/simulator/stock", include_in_schema=False)
    def simulated_stock(data: Stock, user: Actor = Depends(admin)):
        if not repo.automation.enabled:
            raise HTTPException(404, "模拟模式未启用")
        return repo.demo_stock(data)

    @app.get("/health/ready")
    def ready():
        repo.ready()
        return {"status": "ready"}

    @app.get(prefix + "/products", response_model=list[Product])
    def products(user: Actor = Depends(actor)):
        return repo.products()

    @app.put(prefix + "/products/{sku}/stock")
    def stock(sku: Code, draft: StockAdjustment, idempotency_key: Annotated[OperationID, Header()],
              user: Actor = Depends(admin)):
        return repo.adjust_stock(sku, draft, user, idempotency_key)

    @app.get(prefix + "/products/{sku}/stock-events")
    def stock_events(sku: Code, user: Actor = Depends(admin)):
        return repo.stock_events(sku)

    @app.post(prefix + "/orders/{order_id}/change-preview")
    def preview_change(order_id: OrderID, draft: OrderChange, user: Actor = Depends(actor)):
        return {"summary": repo.change_summary(order_id, draft, user)}

    @app.post(prefix + "/orders/{order_id}/changes", response_model=Order)
    def change_order(order_id: OrderID, draft: OrderChange, idempotency_key: Annotated[OperationID, Header()],
                     user: Actor = Depends(actor)):
        return repo.change_order(order_id, draft, user, idempotency_key)

    @app.get(prefix + "/order-operations/{operation_id}", response_model=Order)
    def change_result(operation_id: OperationID, user: Actor = Depends(actor)):
        return repo.change_operation(operation_id, user)

    @app.post(prefix + "/orders/{order_id}/events", response_model=Order)
    def order_event(order_id: OrderID, draft: OrderEvent, user: Actor = Depends(admin)):
        return repo.order_event(order_id, draft, user)

    @app.put(prefix + "/products", response_model=Product)
    def save_product(draft: ProductDraft, user: Actor = Depends(admin)):
        return repo.save_product(draft, user)

    @app.get(prefix + "/orders", response_model=list[Order])
    def orders(user: Actor = Depends(actor)):
        return repo.orders(user)

    @app.post(prefix + "/orders", response_model=Order, status_code=201)
    def create_order(draft: OrderDraft, idempotency_key: Annotated[OperationID, Header()], user: Actor = Depends(admin)):
        return repo.create_order(draft, user, idempotency_key)

    @app.get(prefix + "/orders/{order_id}", response_model=Order)
    def order(order_id: OrderID, user: Actor = Depends(actor)):
        return repo.order(order_id, user)

    @app.post(prefix + "/orders/{order_id}/tracking", response_model=Order)
    def tracking(order_id: OrderID, draft: TrackingDraft, user: Actor = Depends(admin)):
        return repo.add_tracking(order_id, draft, user)

    @app.get(prefix + "/orders/{order_id}/eligibility", response_model=Eligibility)
    def eligibility(order_id: OrderID, sku: Code, kind: CaseKind, user: Actor = Depends(actor)):
        return repo.eligibility(order_id, sku, kind, user)

    @app.get(prefix + "/cases", response_model=list[Case])
    def cases(order_id: OrderID | None = None, user: Actor = Depends(actor)):
        return repo.cases(user, order_id)

    @app.get(prefix + "/cases/{case_id}", response_model=Case)
    def case(case_id: CaseID, user: Actor = Depends(actor)):
        return repo.case(case_id, user)

    @app.post(prefix + "/cases/{case_id}/attachments", response_model=Case)
    def attach_case(case_id: CaseID, draft: AttachmentSelection, user: Actor = Depends(actor)):
        return repo.attach_case(case_id, user, draft.attachment_ids)

    @app.post(prefix + "/cases", response_model=Case, status_code=201)
    def create_case(draft: CaseDraft, idempotency_key: Annotated[OperationID, Header()],
                    user: Actor = Depends(actor)):
        return repo.create_case(draft, idempotency_key, user)

    @app.post(prefix + "/cases/{case_id}/events", response_model=Case)
    def update_case(case_id: CaseID, draft: CaseUpdate, user: Actor = Depends(admin)):
        return repo.update_case(case_id, draft, user)

    @app.get(prefix + "/operations/{operation_id}", response_model=Case)
    def operation(operation_id: OperationID, user: Actor = Depends(actor)):
        return repo.operation(operation_id, user)

    @app.get(prefix + "/audit/{subject}", response_model=list[Audit])
    def audit(subject: Code, user: Actor = Depends(admin)):
        return repo.audit(subject)

    return app


def from_environment():
    root = Path(__file__).resolve().parent
    load_dotenv(root / ".env")
    from mysql_storage import mysql_url
    target = os.getenv("COMMERCE_DATABASE_URL", "").strip()
    if target:
        mysql_url(target)
    path = target or root / os.getenv("COMMERCE_DB_PATH", "data/commerce.db")
    key = os.getenv("COMMERCE_SERVICE_KEY", "")
    if len(key) < 32:
        raise RuntimeError("请设置至少 32 个字符的 COMMERCE_SERVICE_KEY。")
    return_days = int(os.getenv("COMMERCE_RETURN_DAYS", "15"))
    if not 1 <= return_days <= 365:
        raise RuntimeError("COMMERCE_RETURN_DAYS 的有效范围是 1 至 365。")
    mode = os.getenv("COMMERCE_AUTOMATION", "off")
    if mode not in {"off", "mock"}:
        raise RuntimeError("COMMERCE_AUTOMATION 只支持 off 或 mock。")
    url = os.getenv("COMMERCE_SIMULATOR_URL") or None
    provider_key = os.getenv("COMMERCE_SIMULATOR_KEY", "")
    callback_secret = os.getenv("COMMERCE_CALLBACK_SECRET", "")
    if (mode == "mock" and not url) or (url and min(len(provider_key), len(callback_secret)) < 32):
        raise RuntimeError("模拟自动化需要供应商地址和独立密钥。")
    limit = int(os.getenv("COMMERCE_AUTO_REFUND_MAX_CENTS", "100000"))
    if limit <= 0:
        raise RuntimeError("自动退款限额必须为正整数分。")
    repo = Repository(path, return_days, Automation(mode == "mock", limit))
    return create_app(repo, key, provider_url=url, provider_key=provider_key, callback_secret=callback_secret)
