"""Bridge the synchronous Chat pipeline to an SSE response."""
import asyncio
import json
import logging
from concurrent.futures import TimeoutError
from contextvars import ContextVar, copy_context
from os import getenv
from threading import BoundedSemaphore, Event, Thread
from time import perf_counter

from fastapi.responses import StreamingResponse

from errors import classify_error, request_id

current_stream = ContextVar("current_chat_stream", default=None)
_slots = BoundedSemaphore(min(128, max(1, int(getenv("CHAT_STREAM_MAX_CONCURRENT", "16")))))
_logger = logging.getLogger(__name__)


class StreamStopped(BaseException):
    """Cancellation must bypass the ordinary model fallback path."""


def check_stream():
    stream = current_stream.get()
    if stream is not None and stream.stopped.is_set():
        raise StreamStopped()


class ChatStream:
    def __init__(self):
        self.stopped = Event()
        self.loop = asyncio.get_running_loop()
        self.events = asyncio.Queue(maxsize=64)
        self.started = perf_counter()
        self.first_delta = True

    def emit(self, event, payload):
        if self.stopped.is_set():
            raise StreamStopped()
        pending = asyncio.run_coroutine_threadsafe(self.events.put((event, payload)), self.loop)
        try:
            while not self.stopped.is_set():
                try:
                    pending.result(timeout=0.1)
                    return
                except TimeoutError:
                    continue
            raise StreamStopped()
        finally:
            pending.cancel()

    def delta(self, text):
        if self.first_delta:
            self.first_delta = False
            _logger.info("chat_first_delta request_id=%s duration_ms=%.2f",
                         request_id.get(), (perf_counter() - self.started) * 1000)
        self.emit("delta", {"text": text})


def stream_chat(run):
    context = copy_context()

    def work(stream):
        token = current_stream.set(stream)
        try:
            response = run()
            stream.emit("done", response.model_dump(exclude_unset=True))
        except StreamStopped:
            pass
        except Exception as exc:
            error = classify_error(exc)
            try:
                stream.emit("error", {"code": getattr(error, "code", "HTTP_ERROR"),
                                      "message": getattr(error, "message", "问答暂时无法完成，请稍后重试。"),
                                      "status": error.status_code, "request_id": request_id.get()})
            except StreamStopped:
                pass
        finally:
            current_stream.reset(token)
            _slots.release()

    async def events():
        if not _slots.acquire(blocking=False):
            payload = json.dumps({"code": "CHAT_STREAM_BUSY", "status": 503,
                                  "message": "流式问答繁忙，请稍后重试。", "request_id": request_id.get()})
            yield f"event: error\ndata: {payload}\n\n"
            return
        stream = ChatStream()
        worker = Thread(target=context.run, args=(work, stream), daemon=True)
        try:
            worker.start()
        except BaseException:
            _slots.release()
            raise
        try:
            while True:
                try:
                    event, payload = await asyncio.wait_for(stream.events.get(), timeout=10)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                if event != "delta":
                    return
        finally:
            stream.stopped.set()

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
