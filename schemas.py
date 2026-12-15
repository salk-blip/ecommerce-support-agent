"""为现有响应建立类型契约，保持既有 JSON 形状。"""
from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field


class ResponseModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class MessageResponse(ResponseModel):
    message: str


class UserResponse(ResponseModel):
    username: str
    role: Literal["user", "admin"]


class IdentityResponse(MessageResponse):
    user: UserResponse


class RegisterResponse(MessageResponse):
    user_id: int
    username: str


class LoginResponse(ResponseModel):
    access_token: str
    token_type: str
    user: UserResponse


class TicketResponse(ResponseModel):
    id: int
    username: str
    title: str
    description: str
    status: str
    created_at: str


class TicketUpdateResponse(MessageResponse):
    ticket: TicketResponse


class TicketPage(ResponseModel):
    items: list[TicketResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
    next_before_id: int | None = None


class AuditRecord(ResponseModel):
    id: int
    ticket_id: int
    action: str
    old_value: str | None
    new_value: str | None
    operator: str
    created_at: str
    idempotency_key: str | None = None


class AuditPage(ResponseModel):
    ticket_id: int
    total: int
    items: list[AuditRecord]
    limit: int | None = None
    next_before_id: int | None = None


FeedbackRating = Literal["up", "down"]
FeedbackReason = Literal["答非所问", "政策过时", "查单不准", "语气生硬", "其他"]
FeedbackStatus = Literal["open", "resolved", "ignored"]


class MessageFeedback(ResponseModel):
    rating: FeedbackRating
    reason_tag: FeedbackReason | None = None
    comment: str | None = None


class FeedbackReceipt(MessageFeedback):
    message_id: int
    updated_at: datetime


class ChatMessageResponse(ResponseModel):
    id: int
    role: str
    content: str
    created_at: str | None
    references: list["KnowledgeReference"] | None = None
    feedback: MessageFeedback | None = None


class HistoryResponse(ResponseModel):
    session_id: str
    total: int
    limit: int
    offset: int
    messages: list[ChatMessageResponse]
    next_after_id: int | None = None
    state: "ConversationStateSummary | None" = None


class ClarificationResponse(BaseModel):
    missing_slots: list[str]
    pending_slot: str | None
    options: list[str]
    state_version: int
    clarification_count: int


class HandoffRequest(BaseModel, extra="forbid"):
    session_id: str = Field(min_length=1, max_length=100)
    user_report: str = Field(default="", max_length=2000)


class HandoffPending(BaseModel):
    status: Literal["pending_confirmation"]
    confirmation_id: str
    title: str
    description: str


class HandoffCompleted(BaseModel):
    status: Literal["completed"]
    ticket_id: int


class KnowledgeReference(BaseModel):
    title: str
    steps: str
    source_id: str
    source_name: str
    source_version: str
    document_id: str = ""
    source_location: str = ""


class ConversationStateSummary(BaseModel):
    phase: str
    pending_slot: str | None
    clarification_count: int
    state_version: int
    options: list[str]


class Confirmation(ResponseModel):
    status: Literal["pending_confirmation"]
    confirmation_id: str
    tool_name: str
    arguments: dict[str, Any]
    message: str


class PendingAgent(MessageResponse):
    status: Literal["pending_confirmation"]
    confirmation: Confirmation


class ConfirmSuccess(MessageResponse):
    status: Literal["success"]
    tool_name: str
    result: dict[str, Any]


class ConfirmCancelled(MessageResponse):
    status: Literal["cancelled"]


class AgentTicketResult(BaseModel):
    status: Literal["ticket_result"]
    tool_name: Literal["query_ticket", "list_my_tickets"]
    result: TicketResponse | TicketPage | dict[str, Any] | None


class ConfirmationStatus(BaseModel):
    status: Literal["pending", "processing", "completed", "cancelled", "expired", "failed"]
    outcome: ConfirmSuccess | ConfirmCancelled | None
    confirmation: Confirmation | None = None


class ValidationIssue(BaseModel):
    type: str
    loc: list[str | int]
    msg: str


class ErrorBody(BaseModel):
    code: str = Field(examples=["AI_SERVICE_TIMEOUT"])
    message: str | list[ValidationIssue]
    request_id: str
    failure_category: str | None = None
    temporary: bool | None = None
    fallback_action: str | None = None
    history_saved: bool | None = None
    knowledge_found: bool | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody
    detail: str | list[ValidationIssue]


class HealthResponse(BaseModel):
    status: Literal["alive", "ready"]


def error_responses(*codes):
    descriptions = {400: "业务参数不合法", 401: "身份无效或过期", 403: "权限不足", 409: "会话状态版本冲突",
                    404: "资源不存在或不可访问", 422: "请求参数校验失败", 429: "请求过于频繁",
                    500: "内部或数据库操作错误", 502: "AI 服务或响应异常",
                    503: "服务暂时不可用", 504: "AI 服务超时"}
    result = {}
    for code in codes:
        headers = {"X-Request-ID": {"schema": {"type": "string"}, "description": "请求追踪编号"}}
        if code == 401:
            headers["WWW-Authenticate"] = {"schema": {"type": "string"}}
        if code == 429:
            headers["Retry-After"] = {"schema": {"type": "integer"}}
        result[code] = {"model": ErrorResponse, "description": descriptions[code], "headers": headers}
    return result
