"""Authenticated web API and customer-agent orchestration."""

import json
import os
from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Header, Request
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import joinedload

import auth
import rate_limit
import schemas
import ticket
from chat_stream import stream_chat
from concurrency import session_lock
from database import ChatMessage, SessionLocal, init_db, validate_database_bindings
from errors import ServiceError, install_error_handlers, sqlite_connection
from llm.provider import create_client as create_model_client, get_provider
from logging_config import configure_logging
from . import confirmations, dialogue
from .client import CommerceClient, CommerceUnavailable
from .knowledge import Knowledge
from .models import ChangePreview, OrderEvent, StockAdjustment
from .models import (
    Actor, Audit, Case, CaseID, CaseUpdate, Code, OperationID, Order, OrderDraft, OrderID, Payload,
    Product, ProductDraft, TrackingDraft, Username,
)


SessionID = Annotated[str, StringConstraints(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")]


class Credentials(Payload):
    username: Username
    password: str = Field(min_length=8, max_length=128)


class ChatRequest(Payload):
    session_id: SessionID
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class ConfirmationDecision(Payload):
    confirmed: bool = Field(strict=True)


class History(Payload):
    messages: list[schemas.ChatMessageResponse]
    confirmations: list[confirmations.Confirmation]


class TicketUpdate(Payload):
    status: Annotated[str, StringConstraints(pattern=r"^(待处理|处理中|已解决)$")]


def _model():
    keys = ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL")
    values = [os.getenv(key, "").strip() for key in keys]
    if not any(values):
        return None, None
    if not all(values):
        raise RuntimeError("需要同时设置 LLM_API_KEY、LLM_BASE_URL、LLM_MODEL。")
    key, url, _ = values
    sdk = create_model_client(api_key=key, base_url=url, timeout=8, max_retries=0)
    return sdk, get_provider(sdk.chat.completions.create)


def create_app(*, commerce_client=None, knowledge=None):
    @asynccontextmanager
    async def lifespan(app):
        configure_logging()
        target, _ = validate_database_bindings()
        if target is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
        ticket.init_db()
        auth.init_auth_db()
        init_db()
        sdk = None
        try:
            if knowledge is None:
                sdk, provider = _model()
                app.state.knowledge = Knowledge(provider)
            else:
                app.state.knowledge = knowledge
            if commerce_client is not None:
                app.state.commerce = commerce_client
                yield
            else:
                key = os.getenv("COMMERCE_SERVICE_KEY", "")
                if len(key) < 32:
                    raise RuntimeError("请设置至少 32 个字符的 COMMERCE_SERVICE_KEY。")
                url = os.getenv("COMMERCE_URL", "http://127.0.0.1:18182")
                with httpx.Client(base_url=url, timeout=httpx.Timeout(5, connect=2), trust_env=False) as transport:
                    app.state.commerce = CommerceClient(transport, key)
                    yield
        finally:
            if sdk is not None:
                sdk.close()

    app = FastAPI(title="电商智能客服 API", lifespan=lifespan)
    install_error_handlers(app)
    app.state.rate_limiter = rate_limit.RateLimiter.from_env()

    def customer(current: dict = Depends(auth.get_current_user)):
        return Actor(username=current["username"], role="user")

    def admin(current: dict = Depends(auth.require_admin)):
        return Actor(**current)

    def client(request: Request):
        return request.app.state.commerce

    def knowledge_index(request):
        return request.app.state.knowledge

    @app.get("/ops/observability")
    def observability(actor: Actor = Depends(admin)):
        from .telemetry import snapshot
        return snapshot()

    @app.get("/ops/observability/traces/{identifier}")
    def trace(identifier: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,100}$")],
              actor: Actor = Depends(admin)):
        from .telemetry import snapshot
        return snapshot(identifier)

    @app.get("/ops/queue-metrics")
    def queue_metrics(actor: Actor = Depends(admin), service: CommerceClient = Depends(client)):
        return service.request(actor, "GET", "/queue-metrics", dict)

    @app.get("/health/live")
    def live():
        return {"status": "alive"}

    @app.get("/health/ready")
    def ready(service: CommerceClient = Depends(client)):
        with sqlite_connection(ticket.DB_PATH) as db:
            db.execute("SELECT id FROM users LIMIT 1")
        if not service.ready():
            raise CommerceUnavailable()
        return {"status": "ready"}

    @app.post("/auth/register", response_model=schemas.RegisterResponse,
              dependencies=[Depends(rate_limit.enforce_register)], status_code=201)
    def register(data: Credentials):
        try:
            user_id = auth.register_user(data.username, data.password)
        except ValueError as exc:
            raise ServiceError("USER_EXISTS", "用户名已注册。", 409) from exc
        return {"message": "注册成功", "username": data.username, "user_id": user_id}

    @app.post("/auth/login", response_model=schemas.LoginResponse)
    def login(request: Request, form: OAuth2PasswordRequestForm = Depends()):
        limiter = rate_limit.limiter_for(request)
        reservation = limiter.reserve("login", rate_limit.login_subject(request, form.username[:50]))
        try:
            user = auth.authenticate_user(form.username, form.password) if (
                2 <= len(form.username.strip()) <= 50 and 8 <= len(form.password) <= 128
            ) else None
        except Exception:
            limiter.release(reservation)
            raise
        if not user:
            raise ServiceError("INVALID_CREDENTIALS", "用户名或密码错误。", 401)
        limiter.release(reservation)
        return {"access_token": auth.create_access_token(user["username"], user["role"]),
                "token_type": "bearer", "user": user}

    @app.get("/auth/me", response_model=schemas.IdentityResponse)
    def me(user: dict = Depends(auth.get_current_user)):
        return {"message": "已登录", "user": user}

    @app.post("/chat", response_model=dialogue.Answer, dependencies=[Depends(rate_limit.enforce_chat)])
    def chat(data: ChatRequest, request: Request, actor: Actor = Depends(customer),
             service: CommerceClient = Depends(client)):
        return dialogue.respond(service, knowledge_index(request), actor, data.session_id, data.question)

    @app.post("/chat/stream", dependencies=[Depends(rate_limit.enforce_chat)])
    def chat_stream(data: ChatRequest, request: Request, actor: Actor = Depends(customer),
                    service: CommerceClient = Depends(client)):
        index = knowledge_index(request)
        return stream_chat(lambda: dialogue.respond(service, index, actor, data.session_id, data.question))

    @app.get("/chat/history/{session_id}", response_model=History)
    def history(session_id: SessionID, actor: Actor = Depends(customer)):
        with SessionLocal() as db:
            records = db.scalars(select(ChatMessage).options(joinedload(ChatMessage.evidence)).where(
                ChatMessage.username == actor.username, ChatMessage.session_id == session_id,
            ).order_by(ChatMessage.id.desc()).limit(20)).all()
            messages = [{
                "id": row.id, "role": row.role, "content": row.content,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "references": json.loads(row.evidence.references_json) if row.evidence else [],
            } for row in reversed(records)]
            return {"messages": messages, "confirmations": confirmations.latest(db, actor.username, session_id)}

    @app.get("/chat/confirmations/{confirmation_id}", response_model=confirmations.Confirmation)
    def confirmation(confirmation_id: OperationID, actor: Actor = Depends(customer)):
        return confirmations.get(actor.username, confirmation_id)

    @app.post("/chat/confirmations/{confirmation_id}", response_model=confirmations.Confirmation,
              dependencies=[Depends(rate_limit.enforce_confirm)])
    def confirm(confirmation_id: OperationID, data: ConfirmationDecision, actor: Actor = Depends(customer),
                service: CommerceClient = Depends(client)):
        return confirmations.decide(service, actor, confirmation_id, data.confirmed)

    @app.get("/support/orders", response_model=list[Order])
    def my_orders(actor: Actor = Depends(customer), service: CommerceClient = Depends(client)):
        return service.orders(actor)

    @app.get("/support/products", response_model=list[Product])
    def catalog(actor: Actor = Depends(customer), service: CommerceClient = Depends(client)):
        return service.products(actor)

    @app.post("/support/orders/{order_id}/preview", response_model=confirmations.Confirmation)
    def order_preview(order_id: OrderID, data: ChangePreview, actor: Actor = Depends(customer),
                      service: CommerceClient = Depends(client)):
        summary = service.change_preview(actor, order_id, data.change)["summary"]
        with SessionLocal() as db:
            with session_lock((actor.username, data.session_id)):
                result = confirmations.prepare(db, actor, data.session_id, "order_change",
                                               {"order_id": order_id, "change": data.change.model_dump()}, summary)
                db.commit()
                return result

    @app.put("/ops/products/{sku}/stock")
    def stock(sku: Code, data: StockAdjustment, idempotency_key: Annotated[OperationID, Header()],
              actor: Actor = Depends(admin), service: CommerceClient = Depends(client)):
        return service.stock(actor, sku, data, idempotency_key)

    @app.get("/ops/products/{sku}/stock-events")
    def stock_events(sku: Code, actor: Actor = Depends(admin), service: CommerceClient = Depends(client)):
        return service.stock_events(actor, sku)

    @app.post("/ops/orders/{order_id}/events", response_model=Order)
    def order_event(order_id: OrderID, data: OrderEvent, actor: Actor = Depends(admin),
                    service: CommerceClient = Depends(client)):
        return service.order_event(actor, order_id, data)

    @app.get("/support/cases", response_model=list[Case])
    def my_cases(actor: Actor = Depends(customer), service: CommerceClient = Depends(client)):
        return service.cases(actor)

    @app.get("/support/handoffs", response_model=list[schemas.TicketResponse])
    def my_handoffs(actor: Actor = Depends(customer)):
        return ticket.list_tickets(owner_username=actor.username, page=1, page_size=100)["items"]

    @app.get("/ops/products", response_model=list[Product])
    def products(actor: Actor = Depends(admin), service: CommerceClient = Depends(client)):
        return service.products(actor)

    @app.put("/ops/products", response_model=Product)
    def save_product(data: ProductDraft, actor: Actor = Depends(admin), service: CommerceClient = Depends(client)):
        return service.save_product(actor, data)

    @app.get("/ops/orders", response_model=list[Order])
    def orders(actor: Actor = Depends(admin), service: CommerceClient = Depends(client)):
        return service.orders(actor)

    @app.post("/ops/orders", response_model=Order, status_code=201)
    def create_order(data: OrderDraft, idempotency_key: Annotated[OperationID | None, Header()] = None,
                     actor: Actor = Depends(admin), service: CommerceClient = Depends(client)):
        with sqlite_connection(ticket.DB_PATH) as db:
            if not db.execute("SELECT 1 FROM users WHERE username=? AND role='user'", (data.owner,)).fetchone():
                raise ServiceError("OWNER_NOT_FOUND", "请使用已注册的买家用户名。", 422)
        return service.create_order(actor, data, idempotency_key)

    @app.post("/ops/orders/{order_id}/tracking", response_model=Order)
    def tracking(order_id: OrderID, data: TrackingDraft, actor: Actor = Depends(admin),
                 service: CommerceClient = Depends(client)):
        return service.add_tracking(actor, order_id, data)

    @app.get("/ops/cases", response_model=list[Case])
    def cases(actor: Actor = Depends(admin), service: CommerceClient = Depends(client)):
        return service.cases(actor)

    @app.post("/ops/cases/{case_id}/events", response_model=Case)
    def update_case(case_id: CaseID, data: CaseUpdate, actor: Actor = Depends(admin),
                    service: CommerceClient = Depends(client)):
        return service.update_case(actor, case_id, data)

    @app.get("/ops/audit/{subject}", response_model=list[Audit])
    def audit(subject: Code, actor: Actor = Depends(admin), service: CommerceClient = Depends(client)):
        return service.audit(actor, subject)

    @app.get("/ops/handoffs", response_model=list[schemas.TicketResponse])
    def handoffs(actor: Actor = Depends(admin)):
        return ticket.list_tickets(page=1, page_size=100)["items"]

    @app.put("/ops/handoffs/{ticket_id}", response_model=schemas.TicketResponse)
    def update_handoff(ticket_id: int, data: TicketUpdate, actor: Actor = Depends(admin)):
        if ticket.get_ticket(ticket_id) is None:
            raise ServiceError("HANDOFF_NOT_FOUND", "工单不存在。", 404)
        ticket.update_ticket_status(ticket_id, data.status, operator=actor.username)
        return ticket.get_ticket(ticket_id)

    return app
