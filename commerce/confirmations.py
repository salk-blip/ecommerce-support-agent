"""Persist previews and reconcile writes after an ambiguous HTTP result."""

import json
import time
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import Float, Index, String, Text, select, update
from sqlalchemy.dialects.mysql import DOUBLE
from sqlalchemy.orm import Mapped, mapped_column

import ticket
from concurrency import session_lock
from database import Base, SessionLocal
from errors import ServiceError
from . import attachments
from .client import CommerceUnavailable
from .models import Actor, Case, CaseDraft, OrderChange


class ConfirmationRow(Base):
    __tablename__ = "support_confirmations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner: Mapped[str] = mapped_column(String(50), nullable=False)
    session_id: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    expires_at: Mapped[float] = mapped_column(Float().with_variant(DOUBLE(), "mysql"), nullable=False)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    __table_args__ = (Index("support_confirmations_owner", "owner", "session_id", "status"),)


class Confirmation(BaseModel):
    id: str
    kind: str
    summary: str
    status: str
    result: dict | None = None


def public(row):
    status = row.status
    if status == "pending" and row.expires_at <= time.time():
        status = "expired"
    result = json.loads(row.result) if row.result else None
    if row.kind == "order_change" and result:
        result.pop("address", None)
    return Confirmation(id=row.id, kind=row.kind, summary=row.summary, status=status, result=result)


def supersede(db, owner, session_id):
    db.execute(update(ConfirmationRow).where(
        ConfirmationRow.owner == owner, ConfirmationRow.session_id == session_id,
        ConfirmationRow.status == "pending",
    ).values(status="cancelled"))


def prepare(db, actor, session_id, kind, payload, summary):
    supersede(db, actor.username, session_id)
    row = ConfirmationRow(id=uuid4().hex, owner=actor.username, session_id=session_id,
                          kind=kind, payload=json.dumps(payload, ensure_ascii=False), summary=summary,
                          status="pending", expires_at=time.time() + 15 * 60)
    db.add(row)
    return public(row)


def _get(db, owner, confirmation_id):
    row = db.get(ConfirmationRow, confirmation_id, populate_existing=True)
    if row is None or row.owner != owner:
        raise ServiceError("CONFIRMATION_NOT_FOUND", "没有找到此确认请求。", 404)
    return row


def get(owner, confirmation_id):
    with SessionLocal() as db:
        return public(_get(db, owner, confirmation_id))


def latest(db, owner, session_id):
    records = db.scalars(select(ConfirmationRow).where(
        ConfirmationRow.owner == owner, ConfirmationRow.session_id == session_id,
        ConfirmationRow.status.in_(("pending", "processing")),
    ).order_by((ConfirmationRow.status == "pending").desc(), ConfirmationRow.expires_at.desc()).limit(10))
    return [status for row in records if (status := public(row)).status != "expired"]


def _assign(db, owner, confirmation_id, *, current, status, result=None, unexpired=False, payload=None):
    statement = update(ConfirmationRow).where(
        ConfirmationRow.id == confirmation_id, ConfirmationRow.owner == owner, ConfirmationRow.status == current,
    )
    if unexpired:
        statement = statement.where(ConfirmationRow.expires_at > time.time())
    values = dict(status=status, result=json.dumps(result, ensure_ascii=False) if result is not None else None)
    if payload is not None:
        values["payload"] = json.dumps(payload, ensure_ascii=False)
    changed = db.execute(statement.values(**values)).rowcount
    db.commit()
    return changed == 1


def decide(client, actor: Actor, confirmation_id: str, accepted: bool, attachment_ids=()):
    with SessionLocal() as db:
        session_id = _get(db, actor.username, confirmation_id).session_id
    with session_lock((actor.username, session_id)), session_lock(("attachments", actor.username, None)):
        return _decide(client, actor, confirmation_id, accepted, attachment_ids)


def _decide(client, actor, confirmation_id, accepted, attachment_ids):
    with SessionLocal() as db:
        owner = actor.username
        row = _get(db, owner, confirmation_id)
        payload = None
        if attachment_ids:
            if not accepted or row.kind != "after_sales":
                raise ServiceError("INVALID_ATTACHMENT_SELECTION", "仅售后提交可以携带凭证。", 422)
            current = json.loads(row.payload)
            if public(row).status == "pending":
                attachments.owned(db, owner, attachment_ids)
                payload = current | {"attachment_ids": sorted(set(attachment_ids))}
            elif sorted(set(attachment_ids)) != current.get("attachment_ids", []):
                raise ServiceError("ATTACHMENT_SELECTION_CHANGED", "此请求的凭证已锁定。", 409)
        transition = "processing" if accepted else "cancelled"
        is_new = _assign(db, owner, confirmation_id, current="pending", status=transition, unexpired=True, payload=payload)
        row = _get(db, owner, confirmation_id)
        status = public(row)
        if status.status != "processing":
            return status
        if not accepted:
            raise ServiceError("CONFIRMATION_PROCESSING", "请求已经在处理，可查询结果。", 409)
        kind, data = row.kind, json.loads(row.payload)

    state = "completed"
    try:
        if kind == "handoff":
            result = {"ticket_id": ticket.create_ticket(owner, "电商客服人工协助", data["description"],
                                                       idempotency_key=confirmation_id)}
        elif kind == "order_change":
            result = _recover_order(client, actor, confirmation_id, data, is_new)
        else:
            result = _recover_case(client, actor, confirmation_id, data, is_new)
            attachments.mark_linked(Case.model_validate(result))
    except CommerceUnavailable:
        return status
    except ServiceError as error:
        if error.status_code >= 500:
            raise
        state = "failed"
        result = {"code": error.code, "message": error.message}

    with SessionLocal() as db:
        _assign(db, owner, confirmation_id, current="processing", status=state, result=result)
        return public(_get(db, owner, confirmation_id))


def _recover_order(client, actor, confirmation_id, data, is_new):
    if not is_new:
        try:
            return client.order_operation(actor, confirmation_id).model_dump()
        except ServiceError as error:
            if error.code != "OPERATION_NOT_FOUND":
                raise
    try:
        return client.change_order(actor, data["order_id"], OrderChange.model_validate(data["change"]),
                                   confirmation_id).model_dump()
    except CommerceUnavailable:
        try:
            return client.order_operation(actor, confirmation_id).model_dump()
        except ServiceError as error:
            if error.code == "OPERATION_NOT_FOUND":
                raise CommerceUnavailable() from error
            raise


def _recover_case(client, actor, confirmation_id, data, is_new):
    if not is_new:
        try:
            return client.operation(actor, confirmation_id).model_dump()
        except ServiceError as error:
            if error.code != "OPERATION_NOT_FOUND":
                raise
    try:
        return client.submit(actor, CaseDraft.model_validate(data), confirmation_id).model_dump()
    except CommerceUnavailable:
        try:
            return client.operation(actor, confirmation_id).model_dump()
        except ServiceError as error:
            if error.code == "OPERATION_NOT_FOUND":
                raise CommerceUnavailable() from error
            raise
