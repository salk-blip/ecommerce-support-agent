from typing import TypeVar
from uuid import uuid4

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError

from errors import ServiceError
from .models import Actor, Audit, Case, CaseDraft, CaseUpdate, Eligibility, Order, OrderDraft, Product, ProductDraft, TrackingDraft
from .models import OrderChange, OrderEvent, StockAdjustment
from .telemetry import traced


Record = TypeVar("Record")


class CommerceUnavailable(ServiceError):
    def __init__(self):
        super().__init__("COMMERCE_UNAVAILABLE", "业务服务暂时不可用，请稍后重试。", 503)


class CommerceClient:
    def __init__(self, http: httpx.Client, service_key: str):
        self.http = http
        self.service_key = service_key

    def ready(self):
        try:
            return self.http.get("/health/ready").status_code == 200
        except httpx.HTTPError:
            return False

    @traced("business_http")
    def request(self, actor: Actor, method: str, path: str, response_type: type[Record],
                *, payload: BaseModel | None = None, params=None, operation_id=None) -> Record:
        headers = {
            "X-Commerce-Key": self.service_key,
            "X-Support-User": actor.username,
            "X-Support-Role": actor.role,
        }
        if operation_id:
            headers["Idempotency-Key"] = operation_id
        try:
            response = self.http.request(method, f"/internal/v1{path}", headers=headers, params=params,
                                         json=payload.model_dump(mode="json") if payload else None)
        except httpx.HTTPError as exc:
            raise CommerceUnavailable() from exc
        if response.status_code >= 500 or response.status_code in (401, 403):
            raise CommerceUnavailable()
        try:
            data = response.json()
            if response.status_code >= 400:
                if isinstance(data, dict) and isinstance(data.get("error"), dict):
                    error = data["error"]
                    if isinstance(error.get("code"), str) and isinstance(error.get("message"), str):
                        raise ServiceError(error["code"], error["message"], response.status_code)
                raise ServiceError("COMMERCE_REQUEST", "业务参数无效，请检查后重试。", response.status_code)
            return TypeAdapter(response_type).validate_python(data)
        except (ValueError, ValidationError) as exc:
            raise CommerceUnavailable() from exc

    def products(self, actor):
        return self.request(actor, "GET", "/products", list[Product])

    def stock(self, actor, sku, draft: StockAdjustment, operation_id):
        return self.request(actor, "PUT", f"/products/{sku}/stock", dict, payload=draft, operation_id=operation_id)

    def stock_events(self, actor, sku):
        return self.request(actor, "GET", f"/products/{sku}/stock-events", list[dict])

    def change_preview(self, actor, order_id, draft: OrderChange):
        return self.request(actor, "POST", f"/orders/{order_id}/change-preview", dict, payload=draft)

    def change_order(self, actor, order_id, draft: OrderChange, operation_id):
        return self.request(actor, "POST", f"/orders/{order_id}/changes", Order, payload=draft, operation_id=operation_id)

    def order_operation(self, actor, operation_id):
        return self.request(actor, "GET", f"/order-operations/{operation_id}", Order)

    def order_event(self, actor, order_id, draft: OrderEvent):
        return self.request(actor, "POST", f"/orders/{order_id}/events", Order, payload=draft)

    def save_product(self, actor, draft: ProductDraft):
        return self.request(actor, "PUT", "/products", Product, payload=draft)

    def orders(self, actor):
        return self.request(actor, "GET", "/orders", list[Order])

    def order(self, actor, order_id):
        return self.request(actor, "GET", f"/orders/{order_id}", Order)

    def create_order(self, actor, draft: OrderDraft, operation_id=None):
        return self.request(actor, "POST", "/orders", Order, payload=draft, operation_id=operation_id or uuid4().hex)

    def add_tracking(self, actor, order_id, draft: TrackingDraft):
        return self.request(actor, "POST", f"/orders/{order_id}/tracking", Order, payload=draft)

    def eligibility(self, actor, order_id, sku, kind):
        return self.request(actor, "GET", f"/orders/{order_id}/eligibility", Eligibility,
                            params={"sku": sku, "kind": kind})

    def cases(self, actor, order_id=None):
        params = {"order_id": order_id} if order_id else None
        return self.request(actor, "GET", "/cases", list[Case], params=params)

    def case(self, actor, case_id):
        return self.request(actor, "GET", f"/cases/{case_id}", Case)

    def submit(self, actor, draft: CaseDraft, operation_id):
        return self.request(actor, "POST", "/cases", Case, payload=draft, operation_id=operation_id)

    def attach_case(self, actor, case_id, draft):
        return self.request(actor, "POST", f"/cases/{case_id}/attachments", Case, payload=draft)

    def update_case(self, actor, case_id, draft: CaseUpdate):
        return self.request(actor, "POST", f"/cases/{case_id}/events", Case, payload=draft)

    def operation(self, actor, operation_id):
        return self.request(actor, "GET", f"/operations/{operation_id}", Case)

    def audit(self, actor, subject):
        return self.request(actor, "GET", f"/audit/{subject}", list[Audit])
