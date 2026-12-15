"""Atomic persistence of chat messages, citations and conversation state."""
import json
from os import getenv

from sqlalchemy import delete, func, select
from sqlalchemy.orm import aliased

from commerce.telemetry import trace_id
from database import ChatMessage, ChatMessageEvidence, ChatMessageFeedback, ChatMessageMeta, ChatSession
from state_manager import create_conversation_state, update_conversation_state


def session_messages(username, session_id):
    return (ChatMessage.username == username, ChatMessage.session_id == session_id)


def delete_messages(db, *scope):
    message_ids = select(ChatMessage.id).where(*scope)
    for model in (ChatMessageEvidence, ChatMessageFeedback, ChatMessageMeta):
        db.execute(delete(model).where(model.message_id.in_(message_ids)).execution_options(synchronize_session=False))
    db.execute(delete(ChatMessage).where(*scope).execution_options(synchronize_session=False))


def session_text(text, size):
    return " ".join(text.split())[:size]


def legacy_metadata(first, last):
    return ChatSession(username=first.username, session_id=first.session_id,
                       title=session_text(first.content, 20) if first.role == "user" else "历史会话",
                       preview=session_text(last.content, 60) if last.role == "assistant" else "",
                       created_at=first.created_at, updated_at=last.created_at)


def legacy_session(db, username, session_id):
    scope = session_messages(username, session_id)
    first = db.scalar(select(ChatMessage).where(*scope).order_by(ChatMessage.id).limit(1))
    if first is None:
        return None
    last = db.scalar(select(ChatMessage).where(*scope).order_by(ChatMessage.id.desc()).limit(1))
    return legacy_metadata(first, last)


def list_sessions(db, username, limit):
    current = db.scalars(select(ChatSession).where(ChatSession.username == username)
                         .order_by(ChatSession.updated_at.desc(), ChatSession.session_id).limit(limit)).all()
    recorded = select(ChatSession.session_id).where(ChatSession.username == username)
    old = select(func.min(ChatMessage.id).label("first_id"), func.max(ChatMessage.id).label("last_id")).where(
        ChatMessage.username == username, ChatMessage.session_id.not_in(recorded),
    ).group_by(ChatMessage.session_id).subquery()
    first, last = aliased(ChatMessage), aliased(ChatMessage)
    pairs = db.execute(select(first, last).select_from(old).join(first, first.id == old.c.first_id)
                       .join(last, last.id == old.c.last_id)
                       .order_by(last.created_at.desc(), last.session_id).limit(limit))
    history = [legacy_metadata(first_message, last_message) for first_message, last_message in pairs]
    return sorted(current + history, key=lambda row: (-row.updated_at.timestamp(), row.session_id))[:limit]


def save_chat_turn(db, username, session_id, question, answer, state, decision, *, response_type, references=()):
    """唯一提交点；来源回填、状态更新和历史裁剪与消息写入同事务。"""
    session = db.get(ChatSession, (username, session_id), with_for_update=True)
    if session is None:
        session = legacy_session(db, username, session_id)
        if session is not None:
            db.add(session)
    user_message = ChatMessage(username=username, session_id=session_id, role="user", content=question)
    db.add(user_message)
    db.flush()
    slots = dict(decision.slots)
    for key in decision.patch_keys:
        if key in slots:
            slots[key] = slots[key].model_copy(update={"source_message_id": decision.source_id or user_message.id})
    assistant = ChatMessage(username=username, session_id=session_id, role="assistant", content=answer)
    if references:
        assistant.evidence = ChatMessageEvidence(references_json=json.dumps(
            [reference.model_dump() for reference in references], ensure_ascii=False,
        ))
    db.add(assistant)
    db.flush()
    db.add(ChatMessageMeta(message_id=assistant.id, trace_id=trace_id.get(), intent=decision.intent,
                           response_type=response_type))
    if session is None:
        session = ChatSession(username=username, session_id=session_id, created_at=user_message.created_at,
                              title=session_text(question, 20))
        db.add(session)
    session.preview = session_text(answer, 60)
    session.updated_at = assistant.created_at
    keep = min(2000, max(20, int(getenv("CHAT_MAX_MESSAGES_PER_SESSION", "200"))))
    old_ids = set(db.scalars(select(ChatMessage.id).where(
        *session_messages(username, session_id),
    ).order_by(ChatMessage.id.desc()).offset(keep)))
    for key, slot in slots.items():
        if slot.source_message_id in old_ids:
            slots[key] = slot.model_copy(update={"source_retained": False})
    fields = dict(
        topic_id=decision.topic_id,
        topic_start_message_id=decision.start_id or user_message.id,
        intent=decision.intent, phase=decision.phase,
        slots={key: value.model_dump() for key, value in slots.items()},
        pending_slot=decision.pending_slot, clarification_count=decision.count,
        expires_at=None,
    )
    saved = (update_conversation_state(db, username, session_id, state.version, **fields) if state
             else create_conversation_state(db, username, session_id, **fields))
    if old_ids:
        delete_messages(db, ChatMessage.id.in_(old_ids))
    db.commit()
    return saved
