"""单进程会话锁；登记计数包含等待者，避免锁被提前移除。"""
from contextlib import contextmanager
from functools import wraps
from threading import Lock

_guard = Lock()
_sessions = {}


@contextmanager
def session_lock(key):
    with _guard:
        entry = _sessions.setdefault(key, [Lock(), 0])
        entry[1] += 1
    try:
        with entry[0]:
            yield
    finally:
        with _guard:
            entry[1] -= 1
            if entry[1] == 0:
                del _sessions[key]


def serialize_chat(function):
    @wraps(function)
    def wrapped(data, current_user):
        with session_lock((current_user["username"], data.session_id)):
            return function(data, current_user)
    return wrapped
