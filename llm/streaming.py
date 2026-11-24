"""Consume a text-only SDK stream inside the governed model call."""
from time import monotonic

from errors import ServiceError
from chat_stream import check_stream
from .base import Choice, Completion, Message
from .exceptions import invalid_response


def consume(open_stream, on_delta, timeout):
    deadline = monotonic() + timeout
    parts = []
    finished = False
    check_stream()
    stream = open_stream()
    try:
        for chunk in stream:
            check_stream()
            if monotonic() >= deadline:
                raise ServiceError("AI_SERVICE_TIMEOUT", "AI 流式响应超时。", 504)
            choices = getattr(chunk, "choices", None)
            if not isinstance(choices, (list, tuple)) or len(choices) > 1:
                raise invalid_response()
            for choice in choices:
                delta = getattr(choice, "delta", None)
                if finished or getattr(delta, "tool_calls", None):
                    raise invalid_response()
                text = getattr(delta, "content", None)
                if text is not None and not isinstance(text, str):
                    raise invalid_response()
                if text:
                    parts.append(text)
                    on_delta(text)
                if getattr(choice, "finish_reason", None) is not None:
                    if choice.finish_reason != "stop":
                        raise invalid_response()
                    finished = True
    finally:
        stream.close()
    answer = "".join(parts)
    if not finished or not answer.strip():
        raise invalid_response()
    return Completion((Choice(Message(answer)),))
