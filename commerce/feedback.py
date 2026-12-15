"""Buyer feedback, operations review and export of de-identified evaluation candidates."""

import json
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Annotated, Literal
from unicodedata import normalize

from pydantic import StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import aliased

from concurrency import session_lock
from database import ChatMessage, ChatMessageEvidence, ChatMessageFeedback, ChatMessageMeta, SessionLocal
from errors import ServiceError
from schemas import FeedbackRating, FeedbackReason, FeedbackReceipt, FeedbackStatus, KnowledgeReference, MessageFeedback
from slot_extractor import contains_secret
from .interpretation import IDENTIFIERS
from .models import Payload


RatingFilter = Literal["all", "up", "down"]
StatusFilter = Literal["all", "open", "resolved", "ignored"]
ShortComment = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]


class FeedbackRequest(Payload):
    rating: FeedbackRating
    reason_tag: FeedbackReason | None = None
    comment: ShortComment | None = None


class ReviewRequest(Payload):
    review_status: FeedbackStatus
    reviewer_note: ShortComment | None = None


class BadcaseItem(FeedbackReceipt):
    id: int
    username: str
    session_id: str
    question: str | None
    answer: str
    intent: str | None
    trace_id: str | None
    references: list[KnowledgeReference]
    review_status: FeedbackStatus
    reviewer_note: str | None
    created_at: datetime


class BadcaseList(Payload):
    items: list[BadcaseItem]


class EvaluationCandidate(Payload):
    question: str
    observed_intent: str | None
    reason_tag: FeedbackReason | None


def public_feedback(row):
    if row is not None:
        return MessageFeedback(rating=row.rating, reason_tag=row.reason_tag, comment=row.comment)
    return None


def utc(value):
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


@contextmanager
def feedback_target(username, message_id):
    scope = (ChatMessage.id == message_id, ChatMessage.username == username, ChatMessage.role == "assistant")
    with SessionLocal() as db:
        session_id = db.scalar(select(ChatMessage.session_id).where(*scope))
    if session_id is None:
        raise ServiceError("CHAT_MESSAGE_NOT_FOUND", "没有找到此助手消息。", 404)
    with session_lock((username, session_id)), SessionLocal() as db:
        message = db.scalar(select(ChatMessage).where(*scope, ChatMessage.session_id == session_id).with_for_update())
        if message is None:
            raise ServiceError("CHAT_MESSAGE_NOT_FOUND", "没有找到此助手消息。", 404)
        row = db.scalar(select(ChatMessageFeedback).where(ChatMessageFeedback.message_id == message_id).with_for_update())
        yield db, message, row


def set_feedback(username, message_id, data):
    with feedback_target(username, message_id) as (db, message, row):
        reason = data.reason_tag if data.rating == "down" else None
        comment = (data.comment or None) if data.rating == "down" else None
        now = datetime.now(timezone.utc)
        if row is None:
            row = ChatMessageFeedback(message_id=message.id, username=message.username, session_id=message.session_id,
                                      created_at=now)
            db.add(row)
        if (row.rating, row.reason_tag, row.comment) != (data.rating, reason, comment):
            row.rating, row.reason_tag, row.comment = data.rating, reason, comment
            row.review_status, row.reviewer_note = "open", None
            row.updated_at = now
        db.flush()
        result = FeedbackReceipt(message_id=message.id, updated_at=utc(row.updated_at),
                                 **public_feedback(row).model_dump())
        db.commit()
        return result


def clear_feedback(username, message_id):
    with feedback_target(username, message_id) as (db, _, row):
        if row is not None:
            db.delete(row)
            db.commit()


def badcase_query():
    previous = aliased(ChatMessage)
    question = select(previous.content).where(
        previous.username == ChatMessage.username,
        previous.session_id == ChatMessage.session_id,
        previous.role == "user",
        previous.id < ChatMessage.id,
    ).order_by(previous.id.desc()).limit(1).correlate(ChatMessage).scalar_subquery()
    return (
        select(ChatMessageFeedback, ChatMessage.content, question,
               ChatMessageMeta.intent, ChatMessageMeta.trace_id, ChatMessageEvidence.references_json)
        .join(ChatMessage, ChatMessage.id == ChatMessageFeedback.message_id)
        .outerjoin(ChatMessageMeta, ChatMessageMeta.message_id == ChatMessage.id)
        .outerjoin(ChatMessageEvidence, ChatMessageEvidence.message_id == ChatMessage.id)
        .where(ChatMessage.role == "assistant", ChatMessage.username == ChatMessageFeedback.username,
               ChatMessage.session_id == ChatMessageFeedback.session_id)
    )


def filtered_feedback(query, rating, review_status, reason_tag=None):
    if rating != "all":
        query = query.where(ChatMessageFeedback.rating == rating)
    if review_status != "all":
        query = query.where(ChatMessageFeedback.review_status == review_status)
    if reason_tag is not None:
        query = query.where(ChatMessageFeedback.reason_tag == reason_tag)
    return query.order_by(ChatMessageFeedback.updated_at.desc(), ChatMessageFeedback.id.desc())


def badcase_item(record):
    row, answer, question, intent, trace_id, refs = record
    return BadcaseItem(
        id=row.id, message_id=row.message_id, username=row.username, session_id=row.session_id,
        question=question, answer=answer, intent=intent, trace_id=trace_id,
        references=json.loads(refs) if refs else [], rating=row.rating, reason_tag=row.reason_tag,
        comment=row.comment, review_status=row.review_status, reviewer_note=row.reviewer_note,
        created_at=utc(row.created_at), updated_at=utc(row.updated_at),
    )


def list_feedback(rating, review_status, limit, reason_tag):
    query = filtered_feedback(badcase_query(), rating, review_status, reason_tag).limit(limit)
    with SessionLocal() as db:
        return BadcaseList(items=[badcase_item(record) for record in db.execute(query)])


def review_feedback(feedback_id, data):
    with SessionLocal() as db:
        row = db.get(ChatMessageFeedback, feedback_id, with_for_update=True)
        if row is None:
            raise ServiceError("FEEDBACK_NOT_FOUND", "没有找到此反馈。", 404)
        note = row.reviewer_note
        if "reviewer_note" in data.model_fields_set:
            note = data.reviewer_note or None
        if (row.review_status, row.reviewer_note) != (data.review_status, note):
            row.review_status, row.reviewer_note = data.review_status, note
            row.updated_at = datetime.now(timezone.utc)
        db.flush()
        record = db.execute(badcase_query().where(ChatMessageFeedback.id == feedback_id)).one_or_none()
        if record is None:
            raise ServiceError("FEEDBACK_NOT_FOUND", "没有找到此反馈。", 404)
        result = badcase_item(record)
        db.commit()
        return result


ORDER_OR_CASE = re.compile(r"(?<![A-Za-z0-9])(?:OD|AS)-[A-Za-z0-9-]+", re.I)
PHONE = re.compile(r"(?<![0-9])(?:\+?86[ \t.-]*)?1[ \t.-]*[3-9](?:[ \t.()-]*[0-9]){9}(?![0-9])")
PRIVATE_FIELDS = re.compile(r"(?:收货地址|详细地址|门牌号|手机号码?|联系电话|收件人|用户名)\s*[:=是为]\s*\S", re.I)


def export_feedback(review_status):
    query = filtered_feedback(badcase_query(), "down", review_status)
    candidates = []
    with SessionLocal() as db:
        for row, _, question, intent, _, _ in db.execute(query):
            if not question:
                continue
            question = normalize("NFKC", question)
            if contains_secret(question) or PRIVATE_FIELDS.search(question):
                continue
            question = PHONE.sub("[已隐藏]", question)
            question = ORDER_OR_CASE.sub("[已隐藏]", question)
            question = IDENTIFIERS.sub("[已隐藏]", question)
            question = re.sub(re.escape(row.username), "[已隐藏]", question, flags=re.I)
            candidates.append(EvaluationCandidate(question=question, observed_intent=intent, reason_tag=row.reason_tag))
    return candidates
