"""安全的错误响应、请求追踪与服务异常分类。"""
import logging
import hashlib
import sqlite3
from database_config import guard_database_connection
from time import perf_counter
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from openai import APITimeoutError, APIConnectionError, APIStatusError, APIResponseValidationError
from sqlalchemy.exc import SQLAlchemyError
from mysql_storage import DATABASE_ERRORS, MySQLConnection, is_mysql

logger = logging.getLogger("enterprise_support.errors")
request_id = ContextVar("request_id", default="startup")
_transaction = ContextVar("sqlite_transaction", default=None)
model_attempt_details = ContextVar("model_attempt_details", default=None)


def log_confirmation(outcome, confirmation_id):
    # 确认编号具有操作凭证性质，只记录摘要，不写入原始编号与工具参数。
    reference = hashlib.sha256(confirmation_id.encode()).hexdigest()[:12]
    logger.info("agent_confirmation request_id=%s reference=%s outcome=%s",
                request_id.get(), reference, outcome)


class _BorrowedConnection:
    """嵌套业务函数借用外层事务，不能提前提交或重新 BEGIN。"""
    def __init__(self, connection):
        object.__setattr__(self, "connection", connection)

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def __setattr__(self, name, value):
        setattr(self.connection, name, value)

    def commit(self):
        pass

    def execute(self, sql, *args):
        if sql.strip().upper() == "BEGIN IMMEDIATE":
            return self.connection.cursor()
        return self.connection.execute(sql, *args)


@contextmanager
def shared_sqlite_transaction(path):
    with sqlite_connection(path, timeout=10) as conn:
        conn.execute("BEGIN IMMEDIATE")
        token = _transaction.set((str(path), conn))
        try:
            yield conn
        finally:
            _transaction.reset(token)


class ServiceError(Exception):
    def __init__(self, code, message, status_code, *, failure_category=None):
        self.code, self.message, self.status_code = code, message, status_code
        self.failure_category = failure_category or MODEL_FAILURES.get(code)
        super().__init__(message)


MODEL_FAILURES = {
    "AI_SERVICE_TIMEOUT": "AI_TIMEOUT",
    "AI_CONNECTION_FAILED": "AI_NETWORK_ERROR",
    "LLM_CONFIGURATION_ERROR": "AI_CONFIG_ERROR",
    "PROMPT_CONFIGURATION_ERROR": "AI_CONFIG_ERROR",
    "PROMPT_VERSION_UNAVAILABLE": "AI_CONFIG_ERROR",
    "PROMPT_TEMPLATE_INVALID": "AI_CONFIG_ERROR",
    "PROMPT_VARIABLE_INVALID": "AI_CONFIG_ERROR",
    "AI_EMPTY_RESPONSE": "AI_INVALID_RESPONSE",
    "AI_INVALID_RESPONSE": "AI_INVALID_RESPONSE",
    "AI_INVALID_JSON": "AI_INVALID_RESPONSE",
    "CLARIFICATION_INVALID_RESPONSE": "AI_INVALID_RESPONSE",
    "RERANKER_INVALID_RESPONSE": "AI_INVALID_RESPONSE",
    "AI_CAPABILITY_UNKNOWN": "AI_CAPABILITY_UNSUPPORTED",
    "AI_CAPABILITY_UNSUPPORTED": "AI_CAPABILITY_UNSUPPORTED",
    "AI_CIRCUIT_OPEN": "AI_CIRCUIT_OPEN",
    "AI_CAPACITY_EXCEEDED": "AI_CONCURRENCY_LIMITED",
}
TEMPORARY_FAILURES = frozenset({
    "AI_TIMEOUT", "AI_RATE_LIMITED", "AI_UPSTREAM_ERROR", "AI_NETWORK_ERROR",
    "AI_CIRCUIT_OPEN", "AI_CONCURRENCY_LIMITED", "AI_BUDGET_EXCEEDED",
})


def classify_error(exc):
    if isinstance(exc, (ServiceError, HTTPException)):
        return exc
    if isinstance(exc, APITimeoutError):
        return ServiceError("AI_SERVICE_TIMEOUT", "AI 服务暂时无法响应，请稍后重试。", 504)
    if isinstance(exc, APIConnectionError):
        return ServiceError("AI_CONNECTION_FAILED", "暂时无法连接 AI 服务，请稍后重试。", 503)
    if isinstance(exc, APIResponseValidationError):
        return ServiceError("AI_INVALID_RESPONSE", "AI 服务返回结构异常，请稍后重试。", 502)
    if isinstance(exc, APIStatusError):
        status = exc.status_code
        if status == 429:
            category = "AI_RATE_LIMITED"
        elif status in (401, 403):
            category = "AI_AUTH_ERROR"
        elif 400 <= status < 500 and status != 408:
            category = "AI_CONFIG_ERROR"
        else:
            category = "AI_UPSTREAM_ERROR"
        message = "AI 服务配置异常，请联系管理员。" if category in ("AI_AUTH_ERROR", "AI_CONFIG_ERROR") else "AI 服务调用失败，请稍后重试。"
        error = ServiceError("AI_SERVICE_ERROR", message, 503 if status == 429 else 502,
                             failure_category=category)
        if status == 429:
            from model_governance import retry_after
            from math import ceil
            wait = retry_after(exc)
            if wait is not None:
                error.headers = {"Retry-After": str(ceil(wait))}
        return error
    if isinstance(exc, (*DATABASE_ERRORS, SQLAlchemyError)):
        original = getattr(exc, "orig", exc)
        code = getattr(original, "sqlite_errorcode", 0)
        mysql_args = getattr(original, "args", ())
        if ((code and (code & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED))
                or "locked" in str(original).lower()
                or (mysql_args and mysql_args[0] in (1205, 1213))):
            return ServiceError("DATABASE_BUSY", "数据库繁忙，请稍后重试。", 503)
        if "unable to open database" in str(original).lower():
            return ServiceError("DATABASE_UNAVAILABLE", "数据库暂时不可用，请稍后重试。", 503)
        return ServiceError("DATABASE_ERROR", "数据库操作失败，请稍后重试。", 500)
    return ServiceError("INTERNAL_ERROR", "服务暂时无法处理请求，请稍后重试。", 500)


def call_ai(create, *, validate_content=True, operation="model", **kwargs):
    model_attempt_details.set(None)
    from prompt_manager import trace_messages
    trace_messages(kwargs.get('messages'),kwargs.get('model'))
    from llm.provider import legacy_completion
    started = perf_counter()
    try:
        return legacy_completion(create, validate_content=validate_content, operation=operation, **kwargs)
    except ServiceError as exc:
        if exc.failure_category:
            exc.latency_ms = (perf_counter() - started) * 1000
            log_model_failure(exc, operation, "reject_model_output", kwargs.get("model"))
        raise


def log_model_failure(error, operation, action, model=None, latency_ms=None):
    from os import getenv
    retries, state, elapsed = model_attempt_details.get() or (None, "not_observed", None)
    try:
        logger.warning(
            "model_failure request_id=%s provider=%s model=%s operation=%s failure_category=%s "
            "latency_ms=%s retry_count=%s fallback_action=%s circuit_breaker_state=%s",
            request_id.get(), getenv("LLM_PROVIDER", "qwen"), model or getenv("LLM_MODEL", "unknown"),
            operation, error.failure_category, getattr(error, "latency_ms", latency_ms if latency_ms is not None else elapsed),
            getattr(error, "retry_count", retries), action, getattr(error, "circuit_breaker_state", state),
        )
    except Exception:
        pass  # 诊断失败不能替代原业务错误。


def _call_ai_transport(create, *, validate_content=True, operation="model", **kwargs):
    started = perf_counter()
    outcome = "failed"
    try:
        try:
            from model_governance import get_governor, sdk_attempt
            try:
                governor = get_governor()
            except ValueError:
                raise ServiceError("LLM_CONFIGURATION_ERROR", "模型治理配置无效，请联系管理员。", 500) from None
            response = governor.call(create, kwargs, operation) if governor.policy.enabled else sdk_attempt(create, kwargs, governor.policy.attempt_timeout)
        except (APITimeoutError, APIConnectionError, APIStatusError, APIResponseValidationError) as exc:
            raise classify_error(exc) from exc
        if validate_content:
            choices = getattr(response, "choices", None)
            if choices is not None and not isinstance(choices, (list, tuple)):
                raise ServiceError("AI_INVALID_RESPONSE", "AI 服务返回结构异常，请稍后重试。", 502)
            message = getattr(choices[0], "message", None) if choices else None
            content = getattr(message, "content", None)
            if content is not None and not isinstance(content, str):
                raise ServiceError("AI_INVALID_RESPONSE", "AI 服务返回结构异常，请稍后重试。", 502)
            if message is None or (not getattr(message, "tool_calls", None) and not (content or "").strip()):
                raise ServiceError("AI_EMPTY_RESPONSE", "AI 服务返回了空内容，请稍后重试。", 502)
        outcome = "success"
        return response
    finally:
        logger.info("model_call request_id=%s operation=%s outcome=%s duration_ms=%.2f",
                    request_id.get(), operation, outcome, (perf_counter() - started) * 1000)


@contextmanager
def sqlite_connection(*args, **kwargs):
    if not is_mysql(args[0]):
        guard_database_connection(args[0])
    active = _transaction.get()
    if active is not None and str(args[0]) == active[0]:
        yield _BorrowedConnection(active[1])
        return
    conn = MySQLConnection(args[0]) if is_mysql(args[0]) else sqlite3.connect(*args, **kwargs)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def install_error_handlers(app):
    @app.middleware("http")
    async def trace_request(request, call_next):
        started = perf_counter()
        status_code = 500
        identifier = uuid4().hex
        request.state.request_id = identifier
        token = request_id.set(identifier)
        attempt_token = model_attempt_details.set(None)
        from commerce.telemetry import trace_id as commerce_trace_id
        trace_token = commerce_trace_id.set(identifier)
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = identifier
            return response
        finally:
            route = getattr(request.scope.get("route"), "path", "<unmatched>")
            logger.info("http_request request_id=%s method=%s route=%s status=%s duration_ms=%.2f",
                        identifier, request.method, route, status_code, (perf_counter() - started) * 1000)
            request_id.reset(token)
            model_attempt_details.reset(attempt_token)
            commerce_trace_id.reset(trace_token)

    async def error_response(request, exc):
        error = classify_error(exc)
        identifier = getattr(request.state, "request_id", uuid4().hex)
        log = logger.error if error.status_code >= 500 else logger.warning
        log("request_id=%s code=%s cause=%s", identifier,
                     getattr(error, "code", "HTTP_ERROR"), type(exc.__cause__ or exc).__name__)
        if isinstance(error, HTTPException):
            code, message, status_code = f"HTTP_{error.status_code}", error.detail, error.status_code
            headers = error.headers
        else:
            code, message, status_code = error.code, error.message, error.status_code
            headers = getattr(error, "headers", None)
        body = {"code": code, "message": message, "request_id": identifier}
        if getattr(error, "failure_category", None):
            body.update(failure_category=error.failure_category,
                        temporary=error.failure_category in TEMPORARY_FAILURES,
                        fallback_action="reject_model_output")
        body.update(getattr(error, "degradation", {}))
        return JSONResponse(status_code=status_code, headers={**(headers or {}), "X-Request-ID": identifier},
                            content={"error": body, "detail": message})

    for kind in (ServiceError, *DATABASE_ERRORS, SQLAlchemyError, HTTPException, Exception):
        app.add_exception_handler(kind, error_response)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        details = [{k: item[k] for k in ("type", "loc", "msg")} for item in exc.errors()]
        return await error_response(request, HTTPException(422, details))
