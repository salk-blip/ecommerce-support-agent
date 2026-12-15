"""SQLite records and transactional invariants for the commerce service."""

import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from . import automation, order_business
from .models import Actor, Case, Eligibility, Line, Order, Product, Tracking
from mysql_schema import COMMERCE as MYSQL_SCHEMA
from mysql_storage import INTEGRITY_ERRORS, MySQLConnection, is_mysql


SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    sku TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
    price_cents INTEGER NOT NULL CHECK(price_cents > 0), description TEXT NOT NULL,
    active INTEGER NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
    delivered_at TEXT
);
CREATE INDEX IF NOT EXISTS orders_owner ON orders(owner, created_at);
CREATE TABLE IF NOT EXISTS order_items (
    order_id TEXT NOT NULL REFERENCES orders(id), sku TEXT NOT NULL REFERENCES products(sku),
    name TEXT NOT NULL, unit_price_cents INTEGER NOT NULL, quantity INTEGER NOT NULL,
    PRIMARY KEY(order_id, sku)
);
CREATE TABLE IF NOT EXISTS order_operations (
    id TEXT PRIMARY KEY, actor TEXT NOT NULL, payload TEXT NOT NULL, order_id TEXT NOT NULL REFERENCES orders(id)
);
CREATE TABLE IF NOT EXISTS tracking_events (
    id INTEGER PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
    carrier TEXT NOT NULL, tracking_number TEXT NOT NULL, status TEXT NOT NULL,
    note TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tracking_order ON tracking_events(order_id, id);
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY, order_id TEXT NOT NULL, owner TEXT NOT NULL, sku TEXT NOT NULL,
    kind TEXT NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL, amount_cents INTEGER NOT NULL,
    public_note TEXT NOT NULL DEFAULT '', reference TEXT, created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY(order_id, sku) REFERENCES order_items(order_id, sku)
);
CREATE INDEX IF NOT EXISTS cases_owner ON cases(owner, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_case_per_item ON cases(order_id, sku)
    WHERE status != 'rejected';
CREATE UNIQUE INDEX IF NOT EXISTS payment_reference ON cases(reference)
    WHERE status = 'refunded';
CREATE TABLE IF NOT EXISTS operations (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, payload TEXT NOT NULL, case_id TEXT NOT NULL REFERENCES cases(id)
);
CREATE TABLE IF NOT EXISTS business_audit (
    id INTEGER PRIMARY KEY, subject TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
    previous_status TEXT, new_status TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_subject ON business_audit(subject, id);
"""

TRACKING_SEQUENCE = {"paid": 0, "shipped": 1, "in_transit": 2, "delivered": 3}


class BusinessError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class Repository:
    def __init__(self, path: Path, return_days: int, automation_policy: automation.Automation | None = None):
        self.path = path
        self.mysql = is_mysql(path)
        self.return_days = return_days
        self.automation = automation_policy or automation.Automation()

    @contextmanager
    def connection(self, *, write=False):
        conn = MySQLConnection(self.path) if self.mysql else sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            if not self.mysql:
                conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self):
        if not self.mysql:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            conn.executescript(MYSQL_SCHEMA if self.mysql else SCHEMA + automation.SCHEMA)
            order_business.initialize(conn)
            conn.execute("""CREATE TABLE IF NOT EXISTS case_attachments (
                case_id VARCHAR(32) NOT NULL,
                attachment_id VARCHAR(32) NOT NULL UNIQUE,
                PRIMARY KEY (case_id, attachment_id), FOREIGN KEY (case_id) REFERENCES cases(id)
            )""")

    def ready(self):
        with self.connection() as conn:
            conn.execute("SELECT id FROM orders LIMIT 1")

    def queue_metrics(self):
        result = {}
        with self.connection() as conn:
            for table in ("provider_jobs", "order_cancellations"):
                rows = conn.execute(f"SELECT status,COUNT(*) AS count,MAX(attempts) AS max_attempts,"
                                    f"MIN(due_at) AS earliest_due FROM {table} GROUP BY status").fetchall()
                result[table] = [{"status": row["status"], "count": row["count"],
                                  "max_attempts": row["max_attempts"],
                                  "overdue_seconds": round(max(0, time.time() - row["earliest_due"]), 2)
                                  if row["status"] in {"queued", "processing"} else 0} for row in rows]
        return result

    @staticmethod
    def _audit(conn, subject, actor, action, before, after, timestamp):
        conn.execute(
            """INSERT INTO business_audit(subject,actor,action,previous_status,new_status,created_at)
               VALUES(?,?,?,?,?,?)""", (subject, actor.username, action, before, after, timestamp),
        )

    def audit(self, subject):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute(
                """SELECT actor,action,previous_status,new_status,created_at FROM business_audit
                   WHERE subject=? ORDER BY id""", (subject,)
            )]

    def products(self):
        with self.connection() as conn:
            return [Product(**row, **order_business.product_details(conn, row["sku"]))
                    for row in conn.execute("SELECT * FROM products ORDER BY sku LIMIT 100")]

    def save_product(self, draft, actor):
        updated_at = now()
        with self.connection(write=True) as conn:
            old = conn.execute("SELECT active FROM products WHERE sku=?", (draft.sku,)).fetchone()
            values = draft.model_dump() | {"updated_at": updated_at}
            if old is None:
                conn.execute("""INSERT INTO products(sku,name,category,price_cents,description,active,updated_at)
                                VALUES(:sku,:name,:category,:price_cents,:description,:active,:updated_at)""", values)
            else:
                conn.execute("""UPDATE products SET name=:name, category=:category, price_cents=:price_cents,
                                description=:description,active=:active,updated_at=:updated_at WHERE sku=:sku""", values)
            before = ("active" if old["active"] else "inactive") if old else None
            self._audit(conn, draft.sku, actor, "save_product", before,
                        "active" if draft.active else "inactive", updated_at)
            prior = conn.execute("SELECT spu FROM sku_details WHERE sku=?", (draft.sku,)).fetchone()
            family = draft.spu or (prior["spu"] if prior else draft.sku)
            if prior and prior["spu"] != family and conn.execute(
                "SELECT 1 FROM stock_reservations WHERE sku=?", (draft.sku,),
            ).fetchone():
                raise BusinessError(409, "SPU_RESERVED", "商品已有库存预留，暂时不能更改商品组。")
            conn.execute("INSERT OR IGNORE INTO sku_details VALUES(?,?,?,?)", (draft.sku, family, draft.color, draft.size))
            conn.execute("UPDATE sku_details SET spu=?,color=?,size=? WHERE sku=?",
                         (family, draft.color, draft.size, draft.sku))
            return Product(**{**draft.model_dump(), **order_business.product_details(conn, draft.sku)}, updated_at=updated_at)

    @staticmethod
    def _order_row(conn, order_id, actor):
        row = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        if row is None or (actor.role != "admin" and row["owner"] != actor.username):
            raise BusinessError(404, "ORDER_NOT_FOUND", "没有找到可查询的订单，请核对订单号和登录账号。")
        return row

    @staticmethod
    def _order(conn, row):
        items = [Line(**item) for item in conn.execute(
            "SELECT sku,name,unit_price_cents,quantity FROM order_items WHERE order_id=? ORDER BY sku", (row["id"],)
        )]
        tracking = [Tracking(**event) for event in conn.execute(
            """SELECT carrier,tracking_number,status,note,created_at
               FROM tracking_events WHERE order_id=? ORDER BY id""", (row["id"],)
        )]
        hold = conn.execute("SELECT state FROM fulfillment_holds WHERE order_id=?", (row["id"],)).fetchone()
        return Order(**row, items=items, tracking=tracking, fulfillment=hold["state"] if hold else None,
                     total_cents=sum(item.unit_price_cents * item.quantity for item in items),
                     **order_business.order_details(conn, row))

    def order(self, order_id, actor):
        with self.connection() as conn:
            return self._order(conn, self._order_row(conn, order_id, actor))

    def orders(self, actor):
        with self.connection() as conn:
            rows = conn.execute(
                """SELECT * FROM orders WHERE (?='admin' OR owner=?)
                   ORDER BY created_at DESC,id DESC LIMIT 100""", (actor.role, actor.username),
            ).fetchall()
            return [self._order(conn, row) for row in rows]

    def create_order(self, draft, actor, operation_id):
        order_id = "OD-" + uuid4().hex[:12].upper()
        created_at = now()
        payload = json.dumps(draft.model_dump(), ensure_ascii=False, sort_keys=True)
        with self.connection(write=True) as conn:
            old = conn.execute("SELECT * FROM order_operations WHERE id=?", (operation_id,)).fetchone()
            if old:
                if old["actor"] != actor.username or old["payload"] != payload:
                    raise BusinessError(409, "OPERATION_CONFLICT", "此订单请求编号已被使用。")
                return self._order(conn, self._order_row(conn, old["order_id"], actor))
            conn.execute("INSERT INTO orders(id,owner,status,created_at) VALUES(?,?,'paid',?)",
                         (order_id, draft.owner, created_at))
            conn.execute("INSERT INTO order_details(order_id,inventory_managed) VALUES(?,1)", (order_id,))
            for item in draft.items:
                product = conn.execute("SELECT * FROM products WHERE sku=? AND active=1", (item.sku,)).fetchone()
                if product is None:
                    raise BusinessError(422, "PRODUCT_UNAVAILABLE", f"商品 {item.sku} 不存在或已下架。")
                order_business.reserve(conn, order_id, item.sku, item.quantity, actor.username)
                conn.execute("INSERT INTO order_items VALUES(?,?,?,?,?)",
                             (order_id, item.sku, product["name"], product["price_cents"], item.quantity))
            self._audit(conn, order_id, actor, "create_order", None, "paid", created_at)
            conn.execute("INSERT INTO order_operations VALUES(?,?,?,?)", (operation_id, actor.username, payload, order_id))
            return self._order(conn, self._order_row(conn, order_id, actor))

    def add_tracking(self, order_id, draft, actor):
        created_at = now()
        with self.connection(write=True) as conn:
            order = self._order_row(conn, order_id, actor)
            details = order_business.order_details(conn, order)
            if order["status"] in {"cancelled", "completed"} or details["fulfillment_stage"] in {"held", "closed"}:
                raise BusinessError(409, "ORDER_TRANSITION", "订单已关闭或暂停履约，无法发货。")
            if conn.execute("SELECT 1 FROM fulfillment_holds WHERE order_id=?", (order_id,)).fetchone():
                raise BusinessError(409, "FULFILLMENT_HELD", "该订单正在退款或已关闭履约，无法录入发货。")
            last = conn.execute(
                """SELECT carrier,tracking_number,status,note FROM tracking_events
                   WHERE order_id=? ORDER BY id DESC LIMIT 1""", (order_id,),
            ).fetchone()
            if last and dict(last) == draft.model_dump():
                return self._order(conn, order)
            if order["status"] == "delivered" or TRACKING_SEQUENCE[draft.status] < TRACKING_SEQUENCE[order["status"]]:
                raise BusinessError(409, "TRACKING_TRANSITION", "物流状态不能回退，签收后无需再录入。")
            if details["inventory_managed"] and order["status"] == "paid":
                if conn.execute("SELECT 1 FROM cases WHERE order_id=? AND status!='rejected'", (order_id,)).fetchone():
                    raise BusinessError(409, "AFTER_SALES_ACTIVE", "订单已有售后申请，请先核实。")
                if details["fulfillment_stage"] != "picking" or draft.status != "shipped":
                    raise BusinessError(409, "ORDER_TRANSITION", "新订单需先开始拣货，再录入发货。")
                order_business.release(conn, order_id, consume=True)
            if details["inventory_managed"] and order["status"] == "shipped" and draft.status == "delivered":
                raise BusinessError(409, "ORDER_TRANSITION", "请先录入运输中，再确认签收。")
            conn.execute(
                """INSERT INTO tracking_events(order_id,carrier,tracking_number,status,note,created_at)
                   VALUES(?,?,?,?,?,?)""",
                (order_id, draft.carrier, draft.tracking_number, draft.status, draft.note, created_at),
            )
            conn.execute("UPDATE orders SET status=?,delivered_at=? WHERE id=?",
                         (draft.status, created_at if draft.status == "delivered" else None, order_id))
            conn.execute("UPDATE order_details SET stage=?,version=version+1 WHERE order_id=?", (draft.status, order_id))
            self._audit(conn, order_id, actor, "record_tracking", order["status"], draft.status, created_at)
            return self._order(conn, self._order_row(conn, order_id, actor))

    def _eligibility(self, conn, order, sku, kind):
        if order["status"] == "cancelled" or order_business.order_details(conn, order)["fulfillment_stage"] in {"held", "closed"}:
            return Eligibility(eligible=False, amount_cents=0, reason="订单已关闭或正在取消处理。")
        item = conn.execute("SELECT * FROM order_items WHERE order_id=? AND sku=?", (order["id"], sku)).fetchone()
        if item is None:
            return Eligibility(eligible=False, amount_cents=0, reason="该商品不属于此订单。")
        if conn.execute("SELECT 1 FROM cases WHERE order_id=? AND sku=? AND status!='rejected'",
                        (order["id"], sku)).fetchone():
            return Eligibility(eligible=False, amount_cents=0, reason="该商品已有在办或已完成的售后，请先查看进度。")
        delivered = order["status"] in {"delivered", "completed"}
        if kind == "refund" and delivered:
            return Eligibility(eligible=False, amount_cents=0, reason="订单已签收，请选择退货退款或换货。")
        if kind != "refund" and not delivered:
            return Eligibility(eligible=False, amount_cents=0, reason="订单尚未签收，可先咨询仅退款。")
        if delivered and datetime.now(timezone.utc) > datetime.fromisoformat(order["delivered_at"]) + timedelta(days=self.return_days):
            return Eligibility(eligible=False, amount_cents=0, reason="已超过当前自助申请期限，可转人工复核。")
        amount = 0 if kind == "exchange" else item["unit_price_cents"] * item["quantity"]
        reason = ("可以提交售后申请。符合规则的申请将在确认后自动处理，其余由运营复核。"
                  if self.automation.enabled else "可以提交售后申请，结果以运营审核为准。")
        return Eligibility(eligible=True, amount_cents=amount, reason=reason)

    def eligibility(self, order_id, sku, kind, actor):
        with self.connection() as conn:
            return self._eligibility(conn, self._order_row(conn, order_id, actor), sku, kind)

    @staticmethod
    def _case(conn, case_id, actor):
        row = conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
        if row is None or (actor.role != "admin" and row["owner"] != actor.username):
            raise BusinessError(404, "CASE_NOT_FOUND", "没有找到可查询的售后单，请核对编号和登录账号。")
        data = {key: row[key] for key in row.keys() if key not in {"active_sku", "refunded_reference"}}
        data.update(automation.Automation.details(conn, case_id))
        data["attachment_ids"] = [item["attachment_id"] for item in conn.execute(
            "SELECT attachment_id FROM case_attachments WHERE case_id=? ORDER BY attachment_id", (case_id,))]
        data["timeline"] = [dict(event) for event in conn.execute(
            """SELECT action,new_status AS stage,created_at FROM business_audit
               WHERE subject=? ORDER BY id""", (case_id,),
        )]
        if actor.role != "admin" and data["status"] != "exchanged":
            data["reference"] = None
        if actor.role != "admin" and data.get("exception_reason"):
            data["exception_reason"] = "需要运营复核，请留意处理进度。"
        return Case(**data)

    def case(self, case_id, actor):
        with self.connection() as conn:
            return self._case(conn, case_id, actor)

    def cases(self, actor, order_id=None):
        with self.connection() as conn:
            if order_id:
                self._order_row(conn, order_id, actor)
            rows = conn.execute(
                """SELECT id FROM cases WHERE (?='admin' OR owner=?) AND (? IS NULL OR order_id=?)
                   ORDER BY created_at DESC,id DESC LIMIT 100""",
                (actor.role, actor.username, order_id, order_id),
            ).fetchall()
            return [self._case(conn, row["id"], actor) for row in rows]

    def operation(self, operation_id, actor):
        with self.connection() as conn:
            row = conn.execute("SELECT case_id FROM operations WHERE id=? AND owner=?",
                               (operation_id, actor.username)).fetchone()
            if row is None:
                raise BusinessError(404, "OPERATION_NOT_FOUND", "没有找到此确认操作。")
            return self._case(conn, row["case_id"], actor)

    def create_case(self, draft, operation_id, actor):
        fields = draft.model_dump(exclude_none=True)
        if not draft.attachment_ids:
            fields.pop("attachment_ids")
        payload = json.dumps(fields, ensure_ascii=False, sort_keys=True)
        with self.connection(write=True) as conn:
            old = conn.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
            if old:
                if old["owner"] != actor.username or old["payload"] != payload:
                    raise BusinessError(409, "OPERATION_CONFLICT", "此确认编号已被使用。")
                return self._case(conn, old["case_id"], actor)
            order = self._order_row(conn, draft.order_id, Actor(username=actor.username, role="user"))
            eligibility = self._eligibility(conn, order, draft.sku, draft.kind)
            if not eligibility.eligible:
                raise BusinessError(409, "CASE_INELIGIBLE", eligibility.reason)
            case_id = "AS-" + uuid4().hex[:12].upper()
            timestamp = now()
            conn.execute(
                """INSERT INTO cases(id,order_id,owner,sku,kind,reason,status,amount_cents,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,'submitted',?,?,?)""",
                (case_id, draft.order_id, actor.username, draft.sku, draft.kind, draft.reason,
                 eligibility.amount_cents, timestamp, timestamp),
            )
            conn.execute("INSERT INTO operations VALUES(?,?,?,?)", (operation_id, actor.username, payload, case_id))
            self._attach(conn, case_id, draft.attachment_ids, ())
            self._audit(conn, case_id, actor, "submit", None, "submitted", timestamp)
            conn.execute("UPDATE order_details SET version=version+1 WHERE order_id=?", (draft.order_id,))
            self.automation.prepare(conn, case_id, order, draft, eligibility.amount_cents, self._audit, timestamp)
            return self._case(conn, case_id, actor)

    @staticmethod
    def _attach(conn, case_id, requested, current):
        additions = sorted(set(requested) - set(current))
        if len(current) + len(additions) > 3:
            raise BusinessError(409, "ATTACHMENT_LIMIT", "每笔售后最多关联 3 张图片。")
        for identifier in additions:
            if conn.execute("SELECT case_id FROM case_attachments WHERE attachment_id=?", (identifier,)).fetchone():
                raise BusinessError(409, "ATTACHMENT_ALREADY_LINKED", "该图片已关联其他售后单。")
            conn.execute("INSERT INTO case_attachments (case_id,attachment_id) VALUES(?,?)", (case_id, identifier))

    def attach_case(self, case_id, actor, ids):
        with self.connection(write=True) as conn:
            case = self._case(conn, case_id, Actor(username=actor.username, role="user"))
            if set(ids).difference(case.attachment_ids) and case.status not in {
                "submitted", "approved", "waiting_return", "processing",
            }:
                raise BusinessError(409, "CASE_CLOSED", "已结束的售后单不能补交凭证。")
            self._attach(conn, case_id, ids, case.attachment_ids)
            return self._case(conn, case_id, actor)

    def update_case(self, case_id, draft, actor):
        with self.connection(write=True) as conn:
            case = self._case(conn, case_id, actor)
            if conn.execute(
                "SELECT 1 FROM provider_jobs WHERE case_id=? AND status!='done'", (case_id,),
            ).fetchone():
                raise BusinessError(409, "AUTOMATION_PENDING", "自动任务仍在处理或对账，请等待确认结果。")
            approved_state = "approved" if case.kind == "refund" else "waiting_return"
            completed_state = "exchanged" if case.kind == "exchange" else "refunded"
            transitions = {
                ("submitted", "approve"): approved_state,
                ("submitted", "reject"): "rejected",
                ("waiting_return", "receive_return"): "processing",
                ("approved", "complete"): completed_state,
                ("processing", "complete"): completed_state,
            }
            after = transitions.get((case.status, draft.action))
            if after is None:
                raise BusinessError(409, "CASE_TRANSITION", "该状态下无法执行此操作，请刷新后检查进度。")
            if draft.action == "reject" and not draft.note:
                raise BusinessError(422, "REJECTION_REASON_REQUIRED", "请填写给用户看的驳回原因。")
            if draft.action == "complete" and not draft.reference:
                raise BusinessError(422, "COMPLETION_REFERENCE_REQUIRED", "请填写实际退款凭证或换货运单号。")
            if draft.action == "complete":
                item = conn.execute("SELECT quantity FROM order_items WHERE order_id=? AND sku=?",
                                     (case.order_id, case.sku)).fetchone()
                if case.kind != "refund":
                    order_business.restock(conn, case.sku, item["quantity"], case.id)
                if case.kind == "exchange":
                    target = case.replacement_sku or case.sku
                    if not conn.execute("SELECT 1 FROM stock_reservations WHERE reference=?", (case.id,)).fetchone():
                        order_business.reserve(conn, case.id, target, item["quantity"], actor.username)
                    order_business.release(conn, case.id, consume=True)
            timestamp = now()
            try:
                conn.execute(
                    """UPDATE cases SET status=?,public_note=?,reference=?,updated_at=?,version=version+1
                       WHERE id=?""",
                    (after, draft.note, draft.reference if draft.action == "complete" else None, timestamp, case_id),
                )
            except INTEGRITY_ERRORS as exc:
                raise BusinessError(409, "DUPLICATE_REFUND_REFERENCE", "该退款凭证已经用于另一张售后单。") from exc
            self._audit(conn, case_id, actor, draft.action, case.status, after, timestamp)
            if after in {"refunded", "exchanged", "rejected"}:
                if after == "rejected":
                    order_business.release(conn, case.id)
                    conn.execute("DELETE FROM fulfillment_holds WHERE case_id=? AND state='held'", (case.id,))
                conn.execute("UPDATE automated_cases SET stage='completed' WHERE case_id=?", (case_id,))
            order = self._order_row(conn, case.order_id, actor)
            if after == "refunded" and case.kind == "refund" and order["status"] == "paid":
                remaining = conn.execute("""SELECT 1 FROM order_items i WHERE i.order_id=? AND NOT EXISTS
                    (SELECT 1 FROM cases c WHERE c.order_id=i.order_id AND c.sku=i.sku AND c.status='refunded')""",
                    (case.order_id,)).fetchone()
                if remaining is None:
                    order_business.release(conn, case.order_id)
                    conn.execute("UPDATE orders SET status='cancelled' WHERE id=?", (case.order_id,))
                    conn.execute("UPDATE order_details SET stage='closed',version=version+1 WHERE order_id=?", (case.order_id,))
            return self._case(conn, case_id, actor)

    def demo_payment(self, record, actor):
        with self.connection(write=True) as conn:
            order = self._order(conn, self._order_row(conn, record.order_id, actor))
            if record.amount_cents != order.total_cents:
                raise BusinessError(422, "PAYMENT_AMOUNT", "模拟原支付金额与订单快照不符。")
            prior = conn.execute("SELECT reference,amount_cents FROM simulated_payments WHERE order_id=?",
                                 (record.order_id,)).fetchone()
            if prior and (prior["reference"], prior["amount_cents"]) != (record.reference, record.amount_cents):
                raise BusinessError(409, "PAYMENT_CONFLICT", "已有不同的原支付记录。")
            try:
                conn.execute("INSERT OR IGNORE INTO simulated_payments VALUES(?,?,?)",
                             (record.order_id, record.reference, record.amount_cents))
            except INTEGRITY_ERRORS as exc:
                raise BusinessError(409, "PAYMENT_CONFLICT", "模拟原支付凭证与订单不符。") from exc
            if not conn.execute("SELECT 1 FROM simulated_payments WHERE order_id=?", (record.order_id,)).fetchone():
                raise BusinessError(409, "PAYMENT_CONFLICT", "模拟原支付凭证已用于其他订单。")
        return record

    def demo_stock(self, record):
        with self.connection(write=True) as conn:
            if not conn.execute("SELECT 1 FROM products WHERE sku=?", (record.sku,)).fetchone():
                raise BusinessError(404, "PRODUCT_UNAVAILABLE", "商品不存在。")
            conn.execute("INSERT OR IGNORE INTO replacement_stock VALUES(?,?,?)",
                         (record.sku, record.family, record.available))
            row = conn.execute("SELECT * FROM replacement_stock WHERE sku=?", (record.sku,)).fetchone()
            conn.execute("INSERT OR IGNORE INTO sku_inventory(sku,on_hand) VALUES(?,?)", (record.sku, record.available))
            conn.execute("UPDATE sku_details SET spu=? WHERE sku=?", (record.family, record.sku))
        return dict(row)

    def next_job(self):
        with self.connection(write=True) as conn:
            eligible = "('queued','processing')" if self.automation.enabled else "('processing')"
            cancellation = conn.execute(
                f"SELECT * FROM order_cancellations WHERE status IN {eligible} AND due_at<=? ORDER BY due_at,id LIMIT 1",
                (time.time(),),
            ).fetchone()
            if cancellation:
                conn.execute("UPDATE order_cancellations SET status='processing',attempts=attempts+1,due_at=? WHERE id=?",
                             (time.time() + 30, cancellation["id"]))
                return automation.ProviderOperation.model_validate_json(cancellation["payload"]), cancellation["attempts"] + 1
            row = conn.execute(
                f"SELECT * FROM provider_jobs WHERE status IN {eligible} AND due_at<=? ORDER BY due_at,id LIMIT 1",
                (time.time(),),
            ).fetchone()
            if row:
                conn.execute("UPDATE provider_jobs SET status='processing',due_at=?,attempts=attempts+1 WHERE id=?",
                             (time.time() + 30, row["id"]))
                return automation.ProviderOperation.model_validate_json(row["payload"]), row["attempts"] + 1
        return None

    def defer_job(self, operation, delay, *, uncertain=False):
        with self.connection(write=True) as conn:
            cancellation = conn.execute("SELECT status FROM order_cancellations WHERE id=?", (operation.case_id,)).fetchone()
            if cancellation:
                if cancellation["status"] == "processing":
                    conn.execute("UPDATE order_cancellations SET due_at=?,exception_reason=? WHERE id=?",
                                 (time.time() + delay, "退款结果待对账，保持暂停履约" if uncertain else None, operation.case_id))
                return
            job = conn.execute("SELECT status FROM provider_jobs WHERE id=?", (operation.id,)).fetchone()
            if job["status"] != "processing":
                return
            conn.execute("UPDATE provider_jobs SET due_at=? WHERE id=?", (time.time() + delay, operation.id))
            if uncertain:
                changed = conn.execute(
                    """UPDATE automated_cases SET exception_reason='供应商结果待对账，请暂勿重复处理'
                       WHERE case_id=? AND exception_reason IS NULL""", (operation.case_id,),
                ).rowcount
                if changed:
                    self._audit(conn, operation.case_id, automation.SYSTEM_ACTOR, "reconcile", None,
                                "reconciliation_pending", now())

    def provider_event(self, event):
        with self.connection(write=True) as conn:
            cancelled = order_business.cancellation_event(self, conn, event)
            if cancelled is not None:
                return cancelled
            return self.automation.apply_event(conn, event, self._audit, now())

    def change_summary(self, order_id, draft, actor):
        return order_business.change_summary(self, order_id, draft, actor)

    def change_order(self, order_id, draft, actor, operation_id):
        return order_business.apply_change(self, order_id, draft, actor, operation_id)

    def change_operation(self, operation_id, actor):
        with self.connection() as conn:
            row = conn.execute("SELECT order_id FROM order_changes WHERE id=? AND owner=?",
                               (operation_id, actor.username)).fetchone()
            if row is None:
                raise BusinessError(404, "OPERATION_NOT_FOUND", "没有找到此变更操作。")
            return self._order(conn, self._order_row(conn, row["order_id"], actor))

    def adjust_stock(self, sku, draft, actor, operation_id):
        return order_business.inventory_adjust(self, sku, draft, actor, operation_id)

    def order_event(self, order_id, draft, actor):
        return order_business.operator_event(self, order_id, draft, actor)

    def stock_events(self, sku):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM inventory_events WHERE sku=? ORDER BY created_at DESC,id DESC LIMIT 100", (sku,))]
