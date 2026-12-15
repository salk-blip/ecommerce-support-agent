
from pathlib import Path
from datetime import datetime, timezone

from sqlalchemy import (
    create_engine,
    Column,
    Integer,
    ForeignKey,
    String,
    Text,
    DateTime,
    Index,
    event,
)
from sqlalchemy.orm import declarative_base, sessionmaker, relationship
from sqlalchemy.engine import Engine
from sqlalchemy.dialects.mysql import DATETIME
from database_config import SETTINGS, get_database_settings, guard_database_connection
from mysql_storage import engine_for, is_mysql

UTC_TIMESTAMP = DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")



# ==========================
# 1. 数据库文件路径
# ==========================

DB_PATH = SETTINGS.path

DATABASE_URL = DB_PATH if is_mysql(DB_PATH) else f"sqlite:///{DB_PATH.as_posix()}"


# ==========================
# 2. 创建数据库引擎
# ==========================

engine = engine_for(DATABASE_URL) if is_mysql(DATABASE_URL) else create_engine(
    DATABASE_URL,
    connect_args={
        "check_same_thread": False
    },
)


@event.listens_for(Engine, "do_connect")
def protect_isolated_engine(dialect, connection_record, args, kwargs):
    if dialect.name == "sqlite" and args:
        guard_database_connection(args[0])


def validate_database_bindings():
    """初始化前验证实际运行绑定，避免先写入一个库再发现配置不一致。"""
    import ticket
    if is_mysql(DB_PATH):
        if ticket.DB_PATH != DB_PATH or engine is not SessionLocal.kw["bind"] or get_database_settings().path != DB_PATH:
            raise RuntimeError("客服数据库绑定与 MySQL 配置不一致。")
        return None, SETTINGS.isolated
    targets = [Path(DB_PATH).resolve(), Path(ticket.DB_PATH).resolve(),
               Path(engine.url.database).resolve(), Path(SessionLocal.kw["bind"].url.database).resolve()]
    if len(set(targets)) != 1:
        raise RuntimeError("工单、聊天和 SessionLocal 的数据库绑定不一致。")
    settings = get_database_settings()
    guard_database_connection(targets[0])
    if settings.isolated and targets[0] != settings.path:
        raise RuntimeError("隔离数据库绑定与 APP_DB_PATH 不一致。")
    return targets[0], settings.isolated


# ==========================
# 3. 创建数据库会话工厂
# ==========================

SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)


# ==========================
# 4. 创建 ORM 基类
# ==========================

Base = declarative_base()


# ==========================
# 5. 聊天记录数据模型
# ==========================

class ChatMessage(Base):
    __tablename__ = "chat_messages"

    __table_args__ = (
        Index(
            "ix_chat_messages_user_session_id",
            "username",
            "session_id",
            "id",
        ),
    )

    # 消息编号
    id = Column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )

    # 用户名
    username = Column(
        String(255),
        nullable=False,
    )

    # 会话编号
    session_id = Column(
        String(255),
        nullable=False,
    )

    # 消息角色：user / assistant
    role = Column(
        String(20),
        nullable=False,
    )

    # 消息内容
    content = Column(
        Text,
        nullable=False,
    )

    # 创建时间
    created_at = Column(
        UTC_TIMESTAMP,
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )


    evidence = relationship("ChatMessageEvidence", uselist=False, cascade="all, delete-orphan")


class ChatMessageEvidence(Base):
    __tablename__ = "chat_message_evidence"

    message_id = Column(Integer, ForeignKey("chat_messages.id"), primary_key=True)
    references_json = Column(Text, nullable=False)


class ChatMessageMeta(Base):
    __tablename__ = "chat_message_meta"
    message_id = Column(Integer, ForeignKey("chat_messages.id", ondelete="CASCADE"), primary_key=True)
    trace_id = Column(String(64), nullable=True)
    intent = Column(String(64), nullable=True)
    response_type = Column(String(32), nullable=True)


class ChatMessageFeedback(Base):
    __tablename__ = "chat_message_feedback"
    __table_args__ = (
        Index("ix_feedback_rating_status", "rating", "review_status", "updated_at"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    message_id = Column(Integer, ForeignKey("chat_messages.id", ondelete="CASCADE"), nullable=False, unique=True)
    username = Column(String(255), nullable=False)
    session_id = Column(String(100), nullable=False)
    rating = Column(String(10), nullable=False)
    reason_tag = Column(String(40), nullable=True)
    comment = Column(String(300), nullable=True)
    review_status = Column(String(20), nullable=False, default="open")
    reviewer_note = Column(String(300), nullable=True)
    created_at = Column(UTC_TIMESTAMP, nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(UTC_TIMESTAMP, nullable=False, default=lambda: datetime.now(timezone.utc))


class SupportAttachment(Base):
    __tablename__ = "support_attachments"
    id = Column(String(32), primary_key=True)
    owner = Column(String(50), nullable=False)
    mime_type = Column(String(40), nullable=False)
    size_bytes = Column(Integer, nullable=False)
    storage_path = Column(String(255), nullable=False)
    sha256 = Column(String(64), nullable=False)
    case_id = Column(String(32), nullable=True, index=True)
    vision_summary = Column(Text, nullable=True)
    created_at = Column(UTC_TIMESTAMP, nullable=False)


class ChatSession(Base):
    __tablename__ = "chat_sessions"
    __table_args__ = (Index("ix_chat_sessions_user_updated", "username", "updated_at"),)

    username = Column(String(255), primary_key=True)
    session_id = Column(String(100), primary_key=True)
    title = Column(String(120), nullable=False)
    preview = Column(String(200), nullable=False)
    created_at = Column(UTC_TIMESTAMP, nullable=False)
    updated_at = Column(UTC_TIMESTAMP, nullable=False)


class ConversationState(Base):
    __tablename__ = "conversation_states"

    username = Column(String(255), primary_key=True)
    session_id = Column(String(255), primary_key=True)
    schema_version = Column(Integer, nullable=False, default=1)
    version = Column(Integer, nullable=False, default=1)
    topic_id = Column(String(36), nullable=False)
    # 消息保留策略会裁剪旧记录，因此此边界编号不建立外键。
    topic_start_message_id = Column(Integer, nullable=True)
    intent = Column(String(100), nullable=True)
    phase = Column(String(50), nullable=False, default="idle")
    slots_json = Column(Text, nullable=False, default="{}")
    pending_slot = Column(String(100), nullable=True)
    clarification_count = Column(Integer, nullable=False, default=0)
    updated_at = Column(UTC_TIMESTAMP, nullable=False)
    expires_at = Column(UTC_TIMESTAMP, nullable=True)



# ==========================
# 5. 初始化数据库
# ==========================

class AgentWorkflow(Base):
    __tablename__ = "agent_workflows"
    workflow_id = Column(String(64), primary_key=True)
    username = Column(String(255), nullable=False, index=True)
    request_key = Column(String(100), nullable=False)
    schema_version = Column(Integer, nullable=False)
    version = Column(Integer, nullable=False)
    status = Column(String(40), nullable=False)
    step = Column(String(40), nullable=False)
    data_json = Column(Text, nullable=False)
    completed_json = Column(Text, nullable=False)
    results_json = Column(Text, nullable=False)
    confirmation_id = Column(String(100), unique=True, nullable=True)
    failure_code = Column(String(100), nullable=True)
    created_at = Column(String(40), nullable=False)
    updated_at = Column(String(40), nullable=False)
    expires_at = Column(String(40), nullable=False)
    lease_until = Column(String(40), nullable=True)
    __table_args__ = (Index("ix_workflow_owner_request", "username", "request_key", unique=True),)


def init_db():
    Base.metadata.create_all(bind=engine)


# ==========================
# 6. 获取数据库会话
# ==========================

def get_db():
    db = SessionLocal()

    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
