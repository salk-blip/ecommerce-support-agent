"""Bounded, content-free traces for intent, retrieval, model calls and workers."""

from collections import Counter, deque
from contextlib import contextmanager
from contextvars import ContextVar
import json
import logging
import math
import threading
from time import perf_counter
from uuid import uuid4
from functools import wraps


log = logging.getLogger("enterprise_support.trace")
trace_id = ContextVar("commerce_trace", default=None)
parent_id = ContextVar("commerce_span", default=None)
_lock = threading.Lock()
_events = deque(maxlen=2000)
_totals = Counter()
FIELDS = frozenset({
    "intent", "source", "confidence", "article_id", "version", "count", "candidates",
    "lexical_count", "vector_count", "cache_hit", "rewritten", "operation", "model",
    "prompt_tokens", "completion_tokens", "total_tokens", "estimated_cost",
    "error_type", "fallback", "queue_depth", "attempt", "enabled",
})


@contextmanager
def trace_session(identifier=None):
    token = trace_id.set(identifier or uuid4().hex)
    try:
        yield trace_id.get()
    finally:
        trace_id.reset(token)


@contextmanager
def span(name, **fields):
    root = None
    if trace_id.get() is None:
        root = trace_id.set(uuid4().hex)
    identifier = uuid4().hex
    event = {"trace_id": trace_id.get(), "span_id": identifier, "parent_id": parent_id.get(), "stage": name}
    parent = parent_id.set(identifier)
    started = perf_counter()
    details = dict(fields)
    try:
        yield details
        event["ok"] = True
    except BaseException as exc:
        event["ok"] = False
        details["error_type"] = type(exc).__name__
        raise
    finally:
        event["duration_ms"] = round((perf_counter() - started) * 1000, 3)
        event.update({key: value for key, value in details.items() if key in FIELDS
                      and (value is None or isinstance(value, (str, bool, int))
                           or isinstance(value, float) and math.isfinite(value))})
        with _lock:
            _events.append(event)
            _totals[name] += 1
            _totals[name + ".errors"] += not event["ok"]
        log.info("commerce_span %s", json.dumps(event, ensure_ascii=False))
        parent_id.reset(parent)
        if root is not None:
            trace_id.reset(root)


def snapshot(identifier=None):
    with _lock:
        events = [dict(event) for event in _events if identifier is None or event["trace_id"] == identifier]
        counts = dict(_totals)
    groups = {}
    for stage in {event["stage"] for event in events}:
        records = [event for event in events if event["stage"] == stage]
        times = sorted(event["duration_ms"] for event in records)
        groups[stage] = {"count": len(records), "p95_ms": times[int((len(times) - 1) * .95)],
                         "cache_hits": sum(bool(event.get("cache_hit")) for event in records),
                         "prompt_tokens": sum(event.get("prompt_tokens", 0) or 0 for event in records),
                         "completion_tokens": sum(event.get("completion_tokens", 0) or 0 for event in records)}
    return {"process_totals": counts, "recent_stages": groups, "events": events[-200:]}


def traced(stage):
    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            with span(stage) as event:
                result = function(*args, **kwargs)
                if isinstance(result, dict) and result.get("turn") is not None:
                    event["intent"] = result["turn"].intent
                return result
        return wrapped
    return decorate
