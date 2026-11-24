"""会话状态仓储。调用方拥有 Session、commit、rollback 和 close 的责任。

username 必须来自可信业务身份。版本校验的原子保障由 UPDATE 的版本条件提供。
返回独立快照，避免其他 Session 更新后 ORM identity map 中的旧版本造成误判。
创建操作会 flush 当前 Session 的待写数据，但不会提交事务。
"""
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import ConversationState


class StateConflictError(ValueError):
    """状态已存在或版本冲突。调用方决定回滚整个业务事务。"""


class InvalidStateError(ValueError):
    pass


@dataclass(frozen=True)
class ConversationStateSnapshot:
    username: str
    session_id: str
    schema_version: int
    version: int
    topic_id: str
    topic_start_message_id: int | None
    intent: str | None
    phase: str
    slots: dict
    pending_slot: str | None
    clarification_count: int
    updated_at: datetime
    expires_at: datetime | None


def _utc(value):
    if not isinstance(value, datetime):
        raise InvalidStateError("时间必须为 datetime。")
    # SQLite 读取 DateTime 后会丢失 tzinfo；本模块写入值统一为 UTC。
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _scope(username, session_id):
    for value in (username, session_id):
        if not isinstance(value, str) or not value.strip() or len(value) > 255:
            raise InvalidStateError("用户名和会话编号必须为非空字符串，最多 255 字符。")
    return ConversationState.username == username, ConversationState.session_id == session_id


def _integer(value, minimum):
    if type(value) is not int or value < minimum:
        raise InvalidStateError("状态整数参数超出允许范围。")


def _encode_slots(slots):
    if not isinstance(slots, dict) or any(not isinstance(key, str) for key in slots):
        raise InvalidStateError("槽位必须为字符串键的 JSON 对象。")
    try:
        return json.dumps(slots, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        raise InvalidStateError("槽位无法转换为有效 JSON。") from None


def _invalid_constant(value):
    raise ValueError("不支持非有限数值")


def _snapshot(row):
    if row.schema_version != 1:
        raise InvalidStateError("不支持此会话状态结构版本。")
    try:
        slots = json.loads(row.slots_json, parse_constant=_invalid_constant)
        if not isinstance(slots, dict):
            raise ValueError()
    except (TypeError, ValueError, RecursionError):
        raise InvalidStateError("会话状态槽位数据损坏。") from None
    return ConversationStateSnapshot(
        username=row.username, session_id=row.session_id,
        schema_version=row.schema_version, version=row.version, topic_id=row.topic_id,
        topic_start_message_id=row.topic_start_message_id, intent=row.intent,
        phase=row.phase, slots=slots, pending_slot=row.pending_slot,
        clarification_count=row.clarification_count, updated_at=_utc(row.updated_at),
        expires_at=_utc(row.expires_at) if row.expires_at is not None else None,
    )


def get_conversation_state(session: Session, username: str, session_id: str):
    row = session.execute(
        select(ConversationState).where(*_scope(username, session_id))
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    return _snapshot(row) if row is not None else None


def validate_state_version(state: ConversationStateSnapshot, expected_version: int):
    _integer(expected_version, 1)
    if state.version != expected_version:
        raise StateConflictError("会话状态版本冲突，请重新读取。")


def _changes(changes):
    values = dict(changes)
    allowed = {"topic_id", "topic_start_message_id", "intent", "phase", "slots",
               "pending_slot", "clarification_count", "expires_at"}
    if values.keys() - allowed:
        raise InvalidStateError("包含不允许修改的状态字段。")
    for field, maximum in (("topic_id", 36), ("intent", 100), ("phase", 50), ("pending_slot", 100)):
        if field not in values:
            continue
        value = values[field]
        if value is None and field in ("intent", "pending_slot"):
            continue
        if not isinstance(value, str) or not value.strip() or len(value) > maximum:
            raise InvalidStateError("状态文本字段无效。")
    if "topic_start_message_id" in values and values["topic_start_message_id"] is not None:
        _integer(values["topic_start_message_id"], 1)
    if "clarification_count" in values:
        _integer(values["clarification_count"], 0)
    if "slots" in values:
        values["slots_json"] = _encode_slots(values.pop("slots"))
    if values.get("expires_at") is not None:
        values["expires_at"] = _utc(values["expires_at"])
    return values


def create_conversation_state(session: Session, username: str, session_id: str, **fields):
    _scope(username, session_id)
    values = dict(topic_id=str(uuid4()), phase="idle", slots_json="{}", clarification_count=0)
    values.update(_changes(fields))
    row = ConversationState(
        username=username, session_id=session_id, schema_version=1, version=1,
        updated_at=datetime.now(timezone.utc), **values,
    )
    # 先暴露外层待写数据自身的错误，避免将其约束失败误报为状态创建冲突。
    session.flush()
    session.add(row)
    try:
        session.flush()
    except IntegrityError:
        # flush 失败后调用方必须 rollback；不能在这里回滚外层业务。
        raise StateConflictError("会话状态创建冲突，请回滚并重新读取。") from None
    return _snapshot(row)


def update_conversation_state(session: Session, username: str, session_id: str,
                              expected_version: int, **fields):
    _integer(expected_version, 1)
    values = _changes(fields)
    values.update(version=expected_version + 1, updated_at=datetime.now(timezone.utc))
    result = session.execute(
        update(ConversationState).where(
            *_scope(username, session_id), ConversationState.version == expected_version,
            ConversationState.schema_version == 1,
        ).values(**values).execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise StateConflictError("会话状态不存在或版本冲突，请重新读取。")
    return get_conversation_state(session, username, session_id)


def reset_conversation_state(session: Session, username: str, session_id: str, expected_version: int):
    return update_conversation_state(
        session, username, session_id, expected_version,
        topic_id=str(uuid4()), topic_start_message_id=None, intent=None, phase="idle",
        slots={}, pending_slot=None, clarification_count=0, expires_at=None,
    )


def expire_conversation_state(state: ConversationStateSnapshot, *, now: datetime | None = None):
    """只判断过期，不写库。到期瞬间视为过期；无截止时间表示长期有效。"""
    moment = _utc(now) if now is not None else datetime.now(timezone.utc)
    return state.expires_at is not None and _utc(state.expires_at) <= moment
