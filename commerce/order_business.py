"""Order changes and a shared, transactional inventory ledger."""

import hashlib
import json
import time
from uuid import uuid4

from .models import Actor, OrderChange, ShippingAddress


SCHEMA = """
CREATE TABLE IF NOT EXISTS sku_details (
    sku VARCHAR(32) PRIMARY KEY, spu VARCHAR(32) NOT NULL, color VARCHAR(500) NOT NULL, size VARCHAR(500) NOT NULL
);
CREATE TABLE IF NOT EXISTS sku_inventory (
    sku VARCHAR(32) PRIMARY KEY, on_hand INT NOT NULL, reserved INT NOT NULL DEFAULT 0,
    version INT NOT NULL DEFAULT 1, CHECK(on_hand>=reserved AND reserved>=0)
);
CREATE TABLE IF NOT EXISTS stock_reservations (
    reference VARCHAR(64) NOT NULL, sku VARCHAR(32) NOT NULL, quantity INT NOT NULL CHECK(quantity>0),
    PRIMARY KEY(reference,sku)
);
CREATE TABLE IF NOT EXISTS inventory_events (
    id VARCHAR(32) PRIMARY KEY, sku VARCHAR(32) NOT NULL, reference VARCHAR(64) NOT NULL,
    action VARCHAR(32) NOT NULL, quantity INT NOT NULL, actor VARCHAR(50) NOT NULL,
    note TEXT NOT NULL, created_at VARCHAR(40) NOT NULL
);
CREATE TABLE IF NOT EXISTS order_details (
    order_id VARCHAR(32) PRIMARY KEY, version INT NOT NULL DEFAULT 1,
    stage VARCHAR(24) NOT NULL DEFAULT 'pending', address TEXT,
    inventory_managed INT NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS order_changes (
    id VARCHAR(32) PRIMARY KEY, owner VARCHAR(50) NOT NULL, order_id VARCHAR(32) NOT NULL,
    payload TEXT NOT NULL, result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS order_cancellations (
    id VARCHAR(32) PRIMARY KEY, order_id VARCHAR(32) NOT NULL,
    status VARCHAR(24) NOT NULL, payload TEXT NOT NULL, due_at DOUBLE NOT NULL,
    attempts INT NOT NULL DEFAULT 0, exception_reason TEXT, reference VARCHAR(120),
    refund_reference VARCHAR(120)
);
CREATE TABLE IF NOT EXISTS cancellation_inbox (
    event_id VARCHAR(120) PRIMARY KEY, digest VARCHAR(64) NOT NULL
);
"""


def fail(code, message):
    from .repository import BusinessError
    raise BusinessError(409, code, message)


def stamp():
    from .repository import now
    return now()


def inventory_event(conn, sku, reference, action, quantity, actor, note=""):
    conn.execute("INSERT INTO inventory_events VALUES(?,?,?,?,?,?,?,?)",
                 (uuid4().hex, sku, reference, action, quantity, actor, note, stamp()))


def reserve(conn, reference, sku, quantity, actor):
    changed = conn.execute("""
        UPDATE sku_inventory SET reserved=reserved+?,version=version+1
        WHERE sku=? AND on_hand-reserved>=?
    """, (quantity, sku, quantity)).rowcount
    if changed != 1:
        fail("STOCK_UNAVAILABLE", "目标规格库存不足或尚未初始化库存。")
    conn.execute("INSERT INTO stock_reservations VALUES(?,?,?)", (reference, sku, quantity))
    inventory_event(conn, sku, reference, "reserve", quantity, actor)


def release(conn, reference, *, consume=False):
    for row in conn.execute("SELECT * FROM stock_reservations WHERE reference=?", (reference,)).fetchall():
        amount = row["quantity"]
        conn.execute("""
            UPDATE sku_inventory SET reserved=reserved-?,on_hand=on_hand-?,version=version+1 WHERE sku=?
        """, (amount, amount if consume else 0, row["sku"]))
        inventory_event(conn, row["sku"], reference, "ship" if consume else "release", amount, "automation")
    conn.execute("DELETE FROM stock_reservations WHERE reference=?", (reference,))


def restock(conn, sku, quantity, reference):
    if conn.execute("UPDATE sku_inventory SET on_hand=on_hand+?,version=version+1 WHERE sku=?",
                    (quantity, sku)).rowcount:
        inventory_event(conn, sku, reference, "inspection_restock", quantity, "automation")


def initialize(conn):
    conn.executescript(SCHEMA)
    conn.execute("""INSERT OR IGNORE INTO sku_details(sku,spu,color,size)
                    SELECT sku,sku,'','' FROM products""")
    conn.execute("""INSERT OR IGNORE INTO order_details(order_id,stage)
                    SELECT id,CASE WHEN status='paid' THEN 'pending' ELSE status END FROM orders""")
    conn.execute("""UPDATE orders SET status='cancelled' WHERE status='paid' AND id IN
                    (SELECT order_id FROM fulfillment_holds WHERE state='closed')""")
    conn.execute("""UPDATE order_details SET stage='closed' WHERE order_id IN
                    (SELECT id FROM orders WHERE status='cancelled')""")
    # Preserve the old exchange pool, including stock already reserved for an active exchange.
    for row in conn.execute("SELECT * FROM replacement_stock").fetchall():
        pending = conn.execute("""SELECT COALESCE(SUM(quantity),0) FROM automated_cases
                                  WHERE replacement_sku=? AND reserved=1""", (row["sku"],)).fetchone()[0]
        conn.execute("INSERT OR IGNORE INTO sku_inventory(sku,on_hand,reserved) VALUES(?,?,?)",
                     (row["sku"], row["available"] + pending, pending))
        conn.execute("UPDATE sku_details SET spu=? WHERE sku=? AND spu=sku", (row["family"], row["sku"]))
    conn.execute("""INSERT OR IGNORE INTO stock_reservations(reference,sku,quantity)
                    SELECT case_id,replacement_sku,quantity FROM automated_cases WHERE reserved=1""")


def product_details(conn, sku):
    row = conn.execute("""SELECT d.spu,d.color,d.size,i.on_hand,i.reserved,i.version AS stock_version
                          FROM sku_details d LEFT JOIN sku_inventory i ON i.sku=d.sku WHERE d.sku=?""",
                       (sku,)).fetchone()
    data = dict(row) if row else {}
    ready = data.get("on_hand") is not None
    return data | {"stock_initialized": ready, "reserved": data.get("reserved") or 0,
                   "stock_version": data.get("stock_version") or 0,
                   "available": data["on_hand"] - data["reserved"] if ready else None}


def order_details(conn, order):
    detail = conn.execute("SELECT * FROM order_details WHERE order_id=?", (order["id"],)).fetchone()
    cancellation = conn.execute("""SELECT status,exception_reason FROM order_cancellations WHERE order_id=?
                                 ORDER BY CASE status WHEN 'processing' THEN 0 WHEN 'queued' THEN 1
                                 WHEN 'manual_review' THEN 2 WHEN 'completed' THEN 3 ELSE 4 END,id DESC LIMIT 1""",
                                 (order["id"],)).fetchone()
    hold = conn.execute("SELECT 1 FROM fulfillment_holds WHERE order_id=?", (order["id"],)).fetchone()
    cases = conn.execute("SELECT 1 FROM cases WHERE order_id=? AND status!='rejected'", (order["id"],)).fetchone()
    actions = []
    if order["status"] == "paid" and detail["stage"] == "pending" and not hold and not cases:
        actions = ["cancel", "address"]
        if detail["inventory_managed"]:
            actions.append("spec")
    return dict(version=detail["version"], fulfillment_stage=detail["stage"],
                address=json.loads(detail["address"]) if detail["address"] else None,
                inventory_managed=bool(detail["inventory_managed"]), allowed_actions=actions,
                cancellation_status=cancellation["status"] if cancellation else None,
                cancellation_reason=cancellation["exception_reason"] if cancellation else None)


def validate_change(repo, conn, order_id, draft, actor):
    order = repo._order_row(conn, order_id, Actor(username=actor.username, role="user"))
    detail = order_details(conn, order)
    if detail["version"] != draft.expected_version:
        fail("ORDER_VERSION", "订单已更新，请刷新并重新确认。")
    if draft.action not in detail["allowed_actions"]:
        fail("ORDER_CHANGE_UNAVAILABLE", "订单已交仓、正在售后或缺少库存接管，暂时无法执行该操作。")
    if draft.action == "cancel" and conn.execute(
        "SELECT 1 FROM order_cancellations WHERE order_id=? AND status NOT IN ('aborted','superseded')", (order_id,)
    ).fetchone():
        fail("CANCEL_STATE", "订单已有取消申请，请查看进度。")
    if draft.action == "spec":
        if conn.execute("SELECT 1 FROM cases WHERE order_id=? AND sku=?", (order_id, draft.sku)).fetchone():
            fail("SPEC_AFTER_SALES_HISTORY", "原商品有售后历史，请联系运营核实规格变更。")
        original = conn.execute("SELECT * FROM order_items WHERE order_id=? AND sku=?",
                                 (order_id, draft.sku)).fetchone()
        target = conn.execute("SELECT p.*,d.spu FROM products p JOIN sku_details d ON p.sku=d.sku WHERE p.sku=?",
                               (draft.target_sku,)).fetchone()
        source = conn.execute("SELECT spu FROM sku_details WHERE sku=?", (draft.sku,)).fetchone()
        if not original or not target or not source or not target["active"] or target["spu"] != source["spu"]:
            fail("SPEC_UNAVAILABLE", "请选择订单中商品对应的同款在售规格。")
        if target["price_cents"] != original["unit_price_cents"]:
            fail("SPEC_PRICE", "当前仅支持与订单成交单价相同的规格。")
        if conn.execute("SELECT 1 FROM order_items WHERE order_id=? AND sku=?", (order_id, draft.target_sku)).fetchone():
            fail("SPEC_DUPLICATE", "目标规格已在订单中，请联系运营处理。")
        stock = conn.execute("SELECT on_hand-reserved FROM sku_inventory WHERE sku=?", (draft.target_sku,)).fetchone()
        if not stock or stock[0] < original["quantity"]:
            fail("STOCK_UNAVAILABLE", "目标规格库存不足。")
    return order


def change_summary(repo, order_id, draft, actor):
    with repo.connection() as conn:
        validate_change(repo, conn, order_id, draft, actor)
        if draft.action == "address":
            address = draft.address
            return f"{order_id} · 修改收货地址\n{address.recipient[:1]}** · {address.phone[:3]}****{address.phone[-4:]}\n{address.province} {address.city} {address.district} · 详细地址已填写"
        if draft.action == "spec":
            return f"{order_id} · 将 {draft.sku} 改为 {draft.target_sku}，数量和成交单价保持一致"
        return f"{order_id} · 取消整笔订单并申请原路退款，退款结果确认前暂停发货"


def apply_change(repo, order_id, draft, actor, operation_id):
    from .automation import ProviderOperation
    payload = json.dumps({"order_id": order_id, **draft.model_dump(mode="json")}, ensure_ascii=False, sort_keys=True)
    with repo.connection(write=True) as conn:
        old = conn.execute("SELECT * FROM order_changes WHERE id=?", (operation_id,)).fetchone()
        if old:
            if old["owner"] != actor.username or old["payload"] != payload:
                fail("OPERATION_CONFLICT", "确认编号已用于其他操作。")
            return repo._order(conn, repo._order_row(conn, order_id, actor))
        order = validate_change(repo, conn, order_id, draft, actor)
        if draft.action == "address":
            conn.execute("UPDATE order_details SET address=? WHERE order_id=?", (draft.address.model_dump_json(), order_id))
        elif draft.action == "spec":
            item = conn.execute("SELECT * FROM order_items WHERE order_id=? AND sku=?", (order_id, draft.sku)).fetchone()
            reserved = conn.execute("SELECT quantity FROM stock_reservations WHERE reference=? AND sku=?",
                                     (order_id, draft.sku)).fetchone()
            if not reserved or reserved[0] != item["quantity"]:
                fail("INVENTORY_NOT_ADOPTED", "原商品预留数量不一致，请运营核实。")
            reserve(conn, order_id, draft.target_sku, item["quantity"], actor.username)
            conn.execute("UPDATE sku_inventory SET reserved=reserved-?,version=version+1 WHERE sku=?",
                         (item["quantity"], draft.sku))
            conn.execute("DELETE FROM stock_reservations WHERE reference=? AND sku=?", (order_id, draft.sku))
            inventory_event(conn, draft.sku, order_id, "release", item["quantity"], actor.username)
            target = conn.execute("SELECT name FROM products WHERE sku=?", (draft.target_sku,)).fetchone()
            conn.execute("UPDATE order_items SET sku=?,name=? WHERE order_id=? AND sku=?",
                         (draft.target_sku, target["name"], order_id, draft.sku))
        else:
            items = conn.execute("SELECT * FROM order_items WHERE order_id=? ORDER BY sku", (order_id,)).fetchall()
            amount = sum(row["quantity"] * row["unit_price_cents"] for row in items)
            pay = conn.execute("SELECT * FROM simulated_payments WHERE order_id=?", (order_id,)).fetchone()
            cancel_id = "AS-" + operation_id[:24].upper()
            operation = ProviderOperation(case_id=cancel_id, order_id=order_id, kind="refund",
                                          sku=items[0]["sku"], quantity=sum(row["quantity"] for row in items),
                                          payment_reference=pay["reference"] if pay else "MISSING-PAYMENT",
                                          amount_cents=amount)
            eligible = repo.automation.enabled and pay and pay["amount_cents"] == amount and amount <= repo.automation.max_refund_cents
            conn.execute("""INSERT INTO order_cancellations(id,order_id,status,payload,due_at,exception_reason)
                            VALUES(?,?,?,?,?,?)""", (cancel_id, order_id, "queued" if eligible else "manual_review",
                            operation.model_dump_json(), time.time(), None if eligible else
                            "需核验原支付记录、退款额度及退款服务配置"))
            conn.execute("UPDATE order_details SET stage='held' WHERE order_id=?", (order_id,))
        conn.execute("UPDATE order_details SET version=version+1 WHERE order_id=?", (order_id,))
        conn.execute("INSERT INTO order_changes VALUES(?,?,?,?,?)",
                     (operation_id, actor.username, order_id, payload, "{}"))
        repo._audit(conn, order_id, actor, "order_" + draft.action, order["status"],
                    "held" if draft.action == "cancel" else order["status"], stamp())
        return repo._order(conn, repo._order_row(conn, order_id, actor))


def cancellation_event(repo, conn, event):
    from .automation import EventConflict, ProviderOperation, SYSTEM_ACTOR
    row = conn.execute("SELECT * FROM order_cancellations WHERE id=?", (event.operation.case_id,)).fetchone()
    if row is None:
        return None
    if ProviderOperation.model_validate_json(row["payload"]) != event.operation:
        raise EventConflict("取消退款回执与原操作不符")
    digest = hashlib.sha256(event.model_dump_json().encode()).hexdigest()
    prior = conn.execute("SELECT digest FROM cancellation_inbox WHERE event_id=?", (event.event_id,)).fetchone()
    if prior:
        if prior[0] != digest:
            raise EventConflict("取消回执编号冲突")
        return False
    if row["status"] != "processing" or event.state not in {"refunded", "failed"}:
        raise EventConflict("取消退款任务状态不符")
    if event.state == "refunded":
        release(conn, row["order_id"])
        conn.execute("UPDATE orders SET status='cancelled' WHERE id=?", (row["order_id"],))
        conn.execute("UPDATE order_details SET stage='closed',version=version+1 WHERE order_id=?", (row["order_id"],))
        status, reason = "completed", None
    else:
        status, reason = "manual_review", "供应商明确拒绝退款，请核实后重试或撤销取消"
        conn.execute("UPDATE order_details SET version=version+1 WHERE order_id=?", (row["order_id"],))
    conn.execute("UPDATE order_cancellations SET status=?,exception_reason=?,refund_reference=? WHERE id=?",
                 (status, reason, event.reference, row["id"]))
    conn.execute("INSERT INTO cancellation_inbox VALUES(?,?)", (event.event_id, digest))
    repo._audit(conn, row["order_id"], SYSTEM_ACTOR, "cancel_" + event.state, "held",
                "cancelled" if status == "completed" else "manual_review", stamp())
    return True


def inventory_adjust(repo, sku, draft, actor, operation_id):
    payload = json.dumps({"sku": sku, **draft.model_dump()}, ensure_ascii=False, sort_keys=True)
    with repo.connection(write=True) as conn:
        old = conn.execute("SELECT * FROM order_changes WHERE id=?", (operation_id,)).fetchone()
        if old:
            if old["owner"] != actor.username or old["payload"] != payload:
                fail("OPERATION_CONFLICT", "库存调整编号已使用。")
            return json.loads(old["result"])
        if not conn.execute("SELECT 1 FROM products WHERE sku=?", (sku,)).fetchone():
            fail("PRODUCT_UNAVAILABLE", "商品不存在。")
        current = conn.execute("SELECT * FROM sku_inventory WHERE sku=?", (sku,)).fetchone()
        if draft.expected_version != (current["version"] if current else 0):
            fail("STOCK_VERSION", "库存已更新，请刷新。")
        if current and draft.on_hand < current["reserved"]:
            fail("STOCK_RESERVED", "在库数量不能少于已预留数量。")
        delta = draft.on_hand - (current["on_hand"] if current else 0)
        conn.execute("INSERT OR IGNORE INTO sku_inventory(sku,on_hand) VALUES(?,?)", (sku, draft.on_hand))
        if current:
            conn.execute("UPDATE sku_inventory SET on_hand=?,version=version+1 WHERE sku=?", (draft.on_hand, sku))
        inventory_event(conn, sku, operation_id, "adjust", delta, actor.username, draft.reason)
        result = product_details(conn, sku)
        conn.execute("INSERT INTO order_changes VALUES(?,?,?,?,?)",
                     (operation_id, actor.username, sku, payload, json.dumps(result)))
        repo._audit(conn, sku, actor, "adjust_stock", None, str(draft.on_hand), stamp())
        return result


def operator_event(repo, order_id, draft, actor):
    from .automation import ProviderOperation
    with repo.connection(write=True) as conn:
        order = repo._order_row(conn, order_id, actor)
        detail = order_details(conn, order)
        if draft.expected_version != detail["version"]:
            fail("ORDER_VERSION", "订单已更新，请刷新。")
        if draft.action == "pick":
            if order["status"] != "paid" or detail["fulfillment_stage"] != "pending":
                fail("ORDER_TRANSITION", "当前订单无法开始拣货。")
            if conn.execute("SELECT 1 FROM fulfillment_holds WHERE order_id=?", (order_id,)).fetchone():
                fail("FULFILLMENT_HELD", "订单正在售后处理，无法拣货。")
            if conn.execute("SELECT 1 FROM cases WHERE order_id=? AND status!='rejected'", (order_id,)).fetchone():
                fail("AFTER_SALES_ACTIVE", "订单已有售后申请，请先核实。")
            conn.execute("UPDATE order_details SET stage='picking' WHERE order_id=?", (order_id,))
        elif draft.action == "complete":
            if order["status"] != "delivered":
                fail("ORDER_TRANSITION", "签收后才可完成订单。")
            conn.execute("UPDATE orders SET status='completed' WHERE id=?", (order_id,))
        elif draft.action == "adopt_stock":
            if order["status"] != "paid" or detail["fulfillment_stage"] != "pending" or detail["inventory_managed"]:
                fail("ORDER_TRANSITION", "仅待处理的历史订单可接管库存。")
            for item in conn.execute("SELECT sku,quantity FROM order_items WHERE order_id=?", (order_id,)).fetchall():
                reserve(conn, order_id, item["sku"], item["quantity"], actor.username)
            conn.execute("UPDATE order_details SET inventory_managed=1 WHERE order_id=?", (order_id,))
        else:
            row = conn.execute("SELECT * FROM order_cancellations WHERE order_id=? AND status='manual_review'",
                               (order_id,)).fetchone()
            if not row:
                fail("CANCEL_STATE", "仅明确失败、待人工核实的取消可重试或撤销。")
            if not draft.note:
                fail("NOTE_REQUIRED", "请填写核实说明。")
            if draft.action == "retry_cancel":
                if not repo.automation.enabled:
                    fail("REFUND_PROVIDER_DISABLED", "请先配置可用的退款服务，再重试。")
                operation = ProviderOperation.model_validate_json(row["payload"])
                pay = conn.execute("SELECT * FROM simulated_payments WHERE order_id=?", (order_id,)).fetchone()
                if not pay or pay["amount_cents"] != operation.amount_cents:
                    fail("PAYMENT_REQUIRED", "请先核实原支付记录。")
                # A fresh provider operation is required after a definitive rejection.
                new_id = "AS-" + uuid4().hex[:24].upper()
                operation = operation.model_copy(update={"case_id": new_id, "payment_reference": pay["reference"]})
                conn.execute("UPDATE order_cancellations SET status='superseded' WHERE id=?", (row["id"],))
                conn.execute("""INSERT INTO order_cancellations(id,order_id,status,payload,due_at,exception_reason)
                                VALUES(?,?,'queued',?,?,NULL)""", (new_id, order_id, operation.model_dump_json(), time.time()))
            else:
                conn.execute("UPDATE order_cancellations SET status='aborted' WHERE id=?", (row["id"],))
                conn.execute("UPDATE order_details SET stage='pending' WHERE order_id=?", (order_id,))
        conn.execute("UPDATE order_details SET version=version+1 WHERE order_id=?", (order_id,))
        repo._audit(conn, order_id, actor, draft.action, detail["fulfillment_stage"], draft.action, stamp())
        return repo._order(conn, repo._order_row(conn, order_id, actor))
