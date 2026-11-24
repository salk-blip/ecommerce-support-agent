"""可选的单进程滑动窗口限流，无外部服务依赖。"""
from collections import deque
import hashlib
import math
import os
from threading import Lock
from time import monotonic

from fastapi import Depends, Request
import auth
from errors import ServiceError


class RateLimiter:
    def __init__(self, enabled=False, limits=None, window=60, max_keys=10000, clock=monotonic):
        if window <= 0 or max_keys < 1:
            raise ValueError("限流窗口与容量必须大于零")
        self.enabled = enabled
        self.limits = {"login": 10, "register": 5, "chat": 30, "agent": 20, "confirm": 60}
        self.limits.update(limits or {})
        if any(value < 1 for value in self.limits.values()):
            raise ValueError("限流配额必须大于零")
        self.window, self.max_keys, self.clock = window, max_keys, clock
        self._lock = Lock()
        self._buckets = {}
        self._next_cleanup = 0

    @classmethod
    def from_env(cls):
        return cls(
            enabled=os.getenv("RATE_LIMIT_ENABLED", "false").lower() in ("true", "1", "yes"),
            limits={key: int(os.getenv(f"RATE_LIMIT_{key.upper()}", str(default)))
                    for key, default in {"login": 10, "register": 5, "chat": 30, "agent": 20, "confirm": 60}.items()},
            window=int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60")),
            max_keys=int(os.getenv("RATE_LIMIT_MAX_KEYS", "10000")),
        )

    def _reject(self, seconds):
        error = ServiceError("RATE_LIMITED", "请求过于频繁，请稍后重试。", 429)
        error.headers = {"Retry-After": str(max(1, math.ceil(seconds)))}
        raise error

    def reserve(self, group, subject):
        if not self.enabled:
            return None
        key = (group, subject)
        now = self.clock()
        with self._lock:
            if now >= self._next_cleanup or len(self._buckets) >= self.max_keys:
                for existing in list(self._buckets):
                    bucket = self._buckets[existing]
                    while bucket and bucket[0][0] <= now - self.window:
                        bucket.popleft()
                    if not bucket:
                        del self._buckets[existing]
                self._next_cleanup = now + self.window
            bucket = self._buckets.get(key)
            if bucket is not None:
                while bucket and bucket[0][0] <= now - self.window:
                    bucket.popleft()
                if len(bucket) >= self.limits[group]:
                    self._reject(bucket[0][0] + self.window - now)
            elif len(self._buckets) >= self.max_keys:
                self._reject(self.window)
            else:
                bucket = self._buckets[key] = deque()
            token = object()
            bucket.append((now, token))
            return key, token

    def release(self, reservation):
        """登录成功或认证服务异常时释放占位；认证失败保留至窗口到期。"""
        if reservation is None:
            return
        key, token = reservation
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is not None:
                remaining = deque(item for item in bucket if item[1] is not token)
                if remaining:
                    self._buckets[key] = remaining
                else:
                    del self._buckets[key]


def limiter_for(request):
    return request.app.state.rate_limiter


def peer(request):
    # 不信任未经配置的转发头；生产代理需显式配置可信来源。
    return request.client.host if request.client else "unknown"


def login_subject(request, username):
    return peer(request), hashlib.sha256(username.strip().encode()).hexdigest()


def enforce_register(request: Request):
    limiter_for(request).reserve("register", peer(request))


def enforce_chat(request: Request, current_user: dict = Depends(auth.get_current_user)):
    limiter_for(request).reserve("chat", current_user["username"])


def enforce_agent(request: Request, current_user: dict = Depends(auth.get_current_user)):
    limiter_for(request).reserve("agent", current_user["username"])


def enforce_confirm(request: Request, current_user: dict = Depends(auth.get_current_user)):
    limiter_for(request).reserve("confirm", current_user["username"])
