"""Atomic persistence of chat messages, citations and conversation state."""
import json

from database import ChatMessage, ChatMessageEvidence
from state_manager import create_conversation_state, update_conversation_state


def save_chat_turn(db, username, session_id, question, answer, state, decision, *, references=()):
    """唯一提交点；来源回填、状态更新和历史裁剪与消息写入同事务。"""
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
    old = db.query(ChatMessage).filter(
        ChatMessage.username == username, ChatMessage.session_id == session_id,
    ).order_by(ChatMessage.id.desc()).offset(20).all()
    old_ids = {item.id for item in old}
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
    for item in old:
        db.delete(item)
    db.commit()
    return saved
