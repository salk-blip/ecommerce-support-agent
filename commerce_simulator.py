"""Isolated simulated payments, shipping and warehouse inspection with signed callbacks."""

import logging
import os
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event, Thread
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException

from commerce.automation import ProviderEvent, ProviderOperation, SimulatedPayment, signature
from commerce.repository import Repository


SCHEMA = """
CREATE TABLE IF NOT EXISTS payments(order_id TEXT PRIMARY KEY, reference TEXT UNIQUE, amount_cents INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY, document TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY, operation_id TEXT NOT NULL, body TEXT NOT NULL,
    due REAL NOT NULL, next_send REAL NOT NULL, sent INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS refunds(
    operation_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, amount_cents INTEGER NOT NULL
);
"""
log = logging.getLogger("enterprise_support.simulator")


class Simulator(Repository):
    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            conn.executescript(SCHEMA)

    def payment(self, data):
        with self.connection(write=True) as conn:
            prior = conn.execute("SELECT * FROM payments WHERE order_id=?", (data.order_id,)).fetchone()
            if prior and dict(prior) != data.model_dump():
                raise HTTPException(409, "模拟支付记录冲突")
            try:
                conn.execute("INSERT OR IGNORE INTO payments VALUES(?,?,?)",
                             (data.order_id, data.reference, data.amount_cents))
            except sqlite3.IntegrityError as exc:
                raise HTTPException(409, "模拟支付记录冲突") from exc
            if not conn.execute("SELECT 1 FROM payments WHERE order_id=?", (data.order_id,)).fetchone():
                raise HTTPException(409, "模拟支付凭证已被使用")
        return data

    @staticmethod
    def events(conn, operation_id, clock):
        return [ProviderEvent.model_validate_json(row[0]) for row in conn.execute(
            "SELECT body FROM events WHERE operation_id=? AND due<=? ORDER BY id", (operation_id, clock),
        )]

    def get(self, operation_id):
        with self.connection() as conn:
            if not conn.execute("SELECT 1 FROM operations WHERE id=?", (operation_id,)).fetchone():
                raise HTTPException(404, "模拟操作不存在")
            return self.events(conn, operation_id, time.time())

    def begin(self, data, *, step_seconds, fail_inspection):
        with self.connection(write=True) as conn:
            prior = conn.execute("SELECT document FROM operations WHERE id=?", (data.id,)).fetchone()
            if prior:
                if ProviderOperation.model_validate_json(prior["document"]) != data:
                    raise HTTPException(409, "同一操作编号参数不一致")
                return self.events(conn, data.id, time.time())
            conn.execute("INSERT INTO operations VALUES(?,?)", (data.id, data.model_dump_json()))
            reference = f"DEMO-{data.kind.upper()}-{data.case_id}"
            if data.kind == "refund":
                payment = conn.execute("SELECT * FROM payments WHERE order_id=?", (data.order_id,)).fetchone()
                reserved = conn.execute("SELECT COALESCE(SUM(amount_cents),0) FROM refunds WHERE order_id=?",
                                        (data.order_id,)).fetchone()[0]
                valid = payment and payment["reference"] == data.payment_reference and (
                    reserved + data.amount_cents <= payment["amount_cents"]
                )
                if valid:
                    conn.execute("INSERT INTO refunds VALUES(?,?,?)", (data.id, data.order_id, data.amount_cents))
                stages = ("refunded" if valid else "failed",)
            elif data.kind == "replacement":
                stages = ("sent",)
            else:
                stages = ("label", "received", "inspection_failed" if fail_inspection else "inspection_ok")
            timestamp = time.time()
            for offset, state in enumerate(stages, 1):
                event = ProviderEvent(event_id=f"{data.id}-{state}", operation=data, state=state, reference=reference)
                due = timestamp + offset * step_seconds
                conn.execute("INSERT INTO events(operation_id,body,due,next_send) VALUES(?,?,?,?)",
                             (data.id, event.model_dump_json(), due, due))
            return self.events(conn, data.id, time.time())

    def next_delivery(self):
        with self.connection(write=True) as conn:
            row = conn.execute(
                "SELECT id,body FROM events WHERE sent=0 AND next_send<=? ORDER BY id LIMIT 1", (time.time(),),
            ).fetchone()
            if row:
                conn.execute("UPDATE events SET next_send=? WHERE id=?", (time.time() + 2, row["id"]))
                return row["id"], row["body"].encode("utf-8")
        return None

    def delivered(self, event_id):
        with self.connection(write=True) as conn:
            conn.execute("UPDATE events SET sent=1 WHERE id=?", (event_id,))


def callbacks(store, callback_url, callback_key, stop):
    with httpx.Client(timeout=3, trust_env=False) as client:
        while not stop.is_set():
            try:
                delivery = store.next_delivery()
                if delivery:
                    event_id, body = delivery
                    timestamp = str(int(time.time()))
                    response = client.post(callback_url, content=body, headers={
                        "Content-Type": "application/json", "X-Event-Time": timestamp,
                        "X-Event-Signature": signature(callback_key, timestamp, body),
                    })
                    if response.is_success:
                        store.delivered(event_id)
                    continue
            except (httpx.HTTPError, sqlite3.Error) as exc:
                log.warning("simulated_event_delivery_retry exception=%s", type(exc).__name__)
            stop.wait(0.25)


def create_app(store, key, *, callback_url=None, callback_key="", step_seconds=2, fail_inspection=False):
    @asynccontextmanager
    async def lifespan(app):
        store.initialize()
        stop = Event()
        sender = Thread(target=callbacks, args=(store, callback_url, callback_key, stop), daemon=True)
        if callback_url:
            sender.start()
        try:
            yield
        finally:
            if callback_url:
                stop.set()
                sender.join(timeout=5)

    app = FastAPI(title="电商沙箱供应商", lifespan=lifespan)

    def authenticate(x_simulator_key: Annotated[str, Header()] = ""):
        if not secrets.compare_digest(x_simulator_key.encode(), key.encode()):
            raise HTTPException(401, "模拟供应商身份验证失败")

    @app.get("/health/ready")
    def ready():
        return {"status": "ready"}

    @app.put("/payments", dependencies=[Depends(authenticate)])
    def payment(data: SimulatedPayment):
        return store.payment(data)

    @app.get("/operations/{operation_id}", response_model=list[ProviderEvent], dependencies=[Depends(authenticate)])
    def get(operation_id: str):
        return store.get(operation_id)

    @app.put("/operations/{operation_id}", response_model=list[ProviderEvent], dependencies=[Depends(authenticate)])
    def put(operation_id: str, data: ProviderOperation):
        if operation_id != data.id:
            raise HTTPException(422, "操作编号与请求不符")
        return store.begin(data, step_seconds=step_seconds, fail_inspection=fail_inspection)

    return app


def from_environment():
    key = os.environ["COMMERCE_SIMULATOR_KEY"]
    callback_key = os.environ["COMMERCE_CALLBACK_SECRET"]
    if min(len(key), len(callback_key)) < 32:
        raise RuntimeError("模拟供应商和回调密钥至少需要 32 个字符。")
    return create_app(Simulator(Path(os.environ["COMMERCE_SIMULATOR_DB"]), 0), key,
                      callback_url=os.environ["COMMERCE_CALLBACK_URL"], callback_key=callback_key)
