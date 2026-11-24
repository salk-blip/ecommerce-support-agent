"""Transactional parts of after-sales automation, shared by the worker and callbacks."""

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Literal

from pydantic import Field, model_validator

from .models import Actor, CaseID, Code, OrderID, Payload, ShortText
from . import order_business


SCHEMA = """
CREATE TABLE IF NOT EXISTS simulated_payments (
    order_id TEXT PRIMARY KEY REFERENCES orders(id), reference TEXT UNIQUE NOT NULL,
    amount_cents INTEGER NOT NULL CHECK(amount_cents > 0)
);
CREATE TABLE IF NOT EXISTS replacement_stock (
    sku TEXT PRIMARY KEY REFERENCES products(sku), family TEXT NOT NULL,
    available INTEGER NOT NULL CHECK(available >= 0)
);
CREATE TABLE IF NOT EXISTS automated_cases (
    case_id TEXT PRIMARY KEY REFERENCES cases(id), stage TEXT NOT NULL, exception_reason TEXT,
    return_tracking TEXT UNIQUE, replacement_sku TEXT, quantity INTEGER NOT NULL,
    reserved INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS fulfillment_holds (
    order_id TEXT PRIMARY KEY REFERENCES orders(id), case_id TEXT NOT NULL REFERENCES cases(id),
    state TEXT NOT NULL CHECK(state IN ('held','closed'))
);
CREATE TABLE IF NOT EXISTS provider_jobs (
    id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued', due_at REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS provider_jobs_due ON provider_jobs(status,due_at);
CREATE TABLE IF NOT EXISTS provider_inbox (
    event_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES provider_jobs(id), digest TEXT NOT NULL
);
"""
SYSTEM_ACTOR = Actor(username="automation", role="admin")


class SimulatedPayment(Payload):
    order_id: OrderID
    reference: ShortText
    amount_cents: int = Field(strict=True, gt=0, le=20_000_000_000)


class Stock(Payload):
    sku: Code
    family: Code
    available: int = Field(strict=True, ge=0, le=1000000)


class ProviderOperation(Payload):
    case_id: CaseID
    order_id: OrderID
    kind: Literal["refund", "return", "replacement"]
    sku: Code
    quantity: int = Field(strict=True, gt=0)
    payment_reference: ShortText | None = None
    amount_cents: int = Field(strict=True, ge=0, default=0)
    return_tracking: ShortText | None = None

    @model_validator(mode="after")
    def required_fields(self):
        if self.kind == "refund" and (not self.payment_reference or self.amount_cents <= 0):
            raise ValueError("退款必须携带原支付凭证和金额")
        if self.kind == "replacement" and not self.return_tracking:
            raise ValueError("换货必须关联退货单")
        return self

    @property
    def id(self):
        return f"{self.case_id}-{self.kind}"


class ProviderEvent(Payload):
    event_id: ShortText
    operation: ProviderOperation
    state: Literal["label", "received", "inspection_ok", "inspection_failed", "refunded", "sent", "failed"]
    reference: ShortText


class EventConflict(ValueError):
    """The event must be retried after missing prerequisites, or is inconsistent."""


def signature(secret, timestamp, body):
    return hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256).hexdigest()


def authentic(secret, timestamp, received, body):
    try:
        recent = abs(int(timestamp) - time.time()) <= 300
    except (ValueError, OverflowError):
        return False
    return bool(secret and recent and hmac.compare_digest(signature(secret, timestamp, body).encode(),
                                                          received.encode()))


@dataclass(frozen=True)
class Automation:
    enabled: bool = False
    max_refund_cents: int = 100_000

    @staticmethod
    def details(conn, case_id):
        row = conn.execute(
            """SELECT a.stage AS automation_stage,a.exception_reason,a.return_tracking,a.replacement_sku,
                      EXISTS(SELECT 1 FROM provider_jobs p WHERE p.case_id=a.case_id AND p.status='processing')
                      AS reconciliation_pending FROM automated_cases a WHERE a.case_id=?""", (case_id,)
        ).fetchone()
        return dict(row) if row else {}

    @staticmethod
    def enqueue(conn, operation):
        conn.execute(
            """INSERT OR IGNORE INTO provider_jobs(id,case_id,payload,due_at) VALUES(?,?,?,?)""",
            (operation.id, operation.case_id, operation.model_dump_json(), time.time()),
        )

    def prepare(self, conn, case_id, order, draft, amount, audit, stamp):
        if not self.enabled:
            return
        item = conn.execute(
            "SELECT * FROM order_items WHERE order_id=? AND sku=?", (order["id"], draft.sku),
        ).fetchone()
        target = (draft.replacement_sku or draft.sku) if draft.kind == "exchange" else None
        reason = self.policy_exception(conn, order, draft.kind, item, target, amount)
        stage = "manual_review" if reason else ("refund_pending" if draft.kind == "refund" else "preparing_return")
        conn.execute(
            """INSERT INTO automated_cases(case_id,stage,exception_reason,replacement_sku,quantity)
               VALUES(?,?,?,?,?)""", (case_id, stage, reason, target, item["quantity"]),
        )
        audit(conn, case_id, SYSTEM_ACTOR, "auto_review" if reason else "auto_eligible", "submitted", stage, stamp)
        if reason:
            return
        action = "refund" if draft.kind == "refund" else "return"
        if action == "refund":
            conn.execute("INSERT INTO fulfillment_holds VALUES(?,?,'held')", (order["id"], case_id))
        if target:
            order_business.reserve(conn, case_id, target, item["quantity"], "automation")
            conn.execute("UPDATE automated_cases SET reserved=1 WHERE case_id=?", (case_id,))
        case = conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
        self.enqueue(conn, self.operation(conn, case, item["quantity"], action))

    def policy_exception(self, conn, order, kind, item, target, amount):
        pay = conn.execute("SELECT amount_cents FROM simulated_payments WHERE order_id=?", (order["id"],)).fetchone()
        if pay is None:
            return "缺少可核验的原支付记录"
        refunded = conn.execute(
            "SELECT COALESCE(SUM(amount_cents),0) FROM cases WHERE order_id=? AND status='refunded'", (order["id"],),
        ).fetchone()[0]
        if amount > min(self.max_refund_cents, pay["amount_cents"] - refunded):
            return "超出自动退款额度或原支付剩余额度"
        if kind == "refund":
            count = conn.execute("SELECT COUNT(*) FROM order_items WHERE order_id=?", (order["id"],)).fetchone()[0]
            detail = conn.execute("SELECT stage FROM order_details WHERE order_id=?", (order["id"],)).fetchone()
            if count != 1 or order["status"] != "paid" or detail["stage"] != "pending":
                return "已发货或多商品订单，需要人工核实履约"
        if target:
            stock = conn.execute(
                """SELECT (s.on_hand-s.reserved) AS available,p.price_cents FROM sku_inventory s JOIN products p ON p.sku=s.sku
                   JOIN sku_details target ON target.sku=s.sku JOIN sku_details original ON original.spu=target.spu
                   WHERE original.sku=? AND s.sku=? AND p.active=1""", (item["sku"], target),
            ).fetchone()
            if not stock or stock["available"] < item["quantity"] or stock["price_cents"] != item["unit_price_cents"]:
                return "替换商品缺货或与原商品型号、价格不符"
        return None

    @staticmethod
    def operation(conn, case, quantity, kind, *, replacement=None, return_tracking=None):
        payment = conn.execute("SELECT reference FROM simulated_payments WHERE order_id=?", (case["order_id"],)).fetchone()
        return ProviderOperation(
            case_id=case["id"], order_id=case["order_id"], kind=kind, sku=replacement or case["sku"],
            quantity=quantity, payment_reference=payment["reference"] if kind == "refund" else None,
            amount_cents=case["amount_cents"] if kind == "refund" else 0, return_tracking=return_tracking,
        )

    @staticmethod
    def release(conn, automatic, *, release_hold=True):
        if automatic["reserved"]:
            order_business.release(conn, automatic["case_id"])
            conn.execute("UPDATE automated_cases SET reserved=0 WHERE case_id=?", (automatic["case_id"],))
        if release_hold:
            conn.execute("DELETE FROM fulfillment_holds WHERE case_id=? AND state='held'", (automatic["case_id"],))

    def apply_event(self, conn, event, audit, stamp):
        operation = event.operation
        job = conn.execute("SELECT * FROM provider_jobs WHERE id=?", (operation.id,)).fetchone()
        if not job or ProviderOperation.model_validate_json(job["payload"]) != operation:
            raise EventConflict("供应商事件与原请求不符")
        digest = hashlib.sha256(event.model_dump_json().encode()).hexdigest()
        existing = conn.execute("SELECT digest FROM provider_inbox WHERE event_id=?", (event.event_id,)).fetchone()
        if existing:
            if existing["digest"] != digest:
                raise EventConflict("供应商事件编号冲突")
            return False
        if job["status"] != "processing":
            raise EventConflict("任务尚未发出或已结束")
        case = conn.execute("SELECT * FROM cases WHERE id=?", (operation.case_id,)).fetchone()
        automatic = conn.execute("SELECT * FROM automated_cases WHERE case_id=?", (operation.case_id,)).fetchone()
        case_status, stage, complete = self.advance(conn, case, automatic, event)
        reference = event.reference if case_status in {"refunded", "exchanged"} else case["reference"]
        conn.execute(
            """UPDATE cases SET status=?,reference=?,updated_at=?,version=version+1 WHERE id=?""",
            (case_status, reference, stamp, case["id"]),
        )
        conn.execute("UPDATE automated_cases SET stage=?,exception_reason=? WHERE case_id=?",
                     (stage, "供应商拒绝或验货未通过，需人工复核" if stage == "manual_review" else None, case["id"]))
        if complete:
            conn.execute("UPDATE provider_jobs SET status='done' WHERE id=?", (operation.id,))
        conn.execute("INSERT INTO provider_inbox VALUES(?,?,?)", (event.event_id, operation.id, digest))
        audit(conn, case["id"], SYSTEM_ACTOR, "provider_" + event.state, case["status"], stage, stamp)
        return True

    def advance(self, conn, case, auto, event):
        kind = event.operation.kind
        state = event.state
        if state == "failed":
            self.release(conn, auto)
            return "submitted", "manual_review", True
        if kind == "refund" and state == "refunded":
            conn.execute("UPDATE fulfillment_holds SET state='closed' WHERE case_id=?", (case["id"],))
            order = conn.execute("SELECT status FROM orders WHERE id=?", (case["order_id"],)).fetchone()
            if order["status"] == "paid":
                order_business.release(conn, case["order_id"])
                conn.execute("UPDATE orders SET status='cancelled' WHERE id=?", (case["order_id"],))
                conn.execute("UPDATE order_details SET stage='closed',version=version+1 WHERE order_id=?", (case["order_id"],))
            return "refunded", "completed", True
        if kind == "replacement" and state == "sent":
            if not auto["reserved"]:
                raise EventConflict("替换库存尚未预留")
            order_business.release(conn, case["id"], consume=True)
            conn.execute("UPDATE automated_cases SET reserved=0 WHERE case_id=?", (case["id"],))
            return "exchanged", "completed", True
        if kind == "return" and state == "label" and auto["return_tracking"] is None:
            conn.execute("UPDATE automated_cases SET return_tracking=? WHERE case_id=?", (event.reference, case["id"]))
            return "waiting_return", "awaiting_return", False
        if kind != "return" or auto["return_tracking"] != event.reference:
            raise EventConflict("退货运单或供应商状态不符")
        if state == "received" and auto["stage"] == "awaiting_return":
            return "processing", "awaiting_inspection", False
        if state == "inspection_failed" and auto["stage"] == "awaiting_inspection":
            self.release(conn, auto)
            return "submitted", "manual_review", True
        if state == "inspection_ok" and auto["stage"] == "awaiting_inspection":
            order_business.restock(conn, case["sku"], auto["quantity"], case["id"])
            replacement = auto["replacement_sku"]
            self.enqueue(conn, self.operation(conn, case, auto["quantity"], "replacement" if replacement else "refund",
                                              replacement=replacement, return_tracking=event.reference))
            stage = "replacement_pending" if replacement else "refund_pending"
            return "processing", stage, True
        raise EventConflict("前置物流或验货事件尚未确认")
