"""Bridge the synchronous Chat pipeline to an SSE response."""
import asyncio
import json
import logging
from contextvars import ContextVar, copy_context
from queue import Empty, Full, Queue
from threading import BoundedSemaphore, Event, Thread
from time import perf_counter

from fastapi.responses import StreamingResponse

from errors import ServiceError, classify_error, request_id

current_stream = ContextVar("current_chat_stream", default=None)
_slots = BoundedSemaphore(8)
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
        self.events = Queue(maxsize=32)
        self.started = perf_counter()
        self.first_delta = True

    def emit(self, event, payload):
        while not self.stopped.is_set():
            try:
                self.events.put((event, payload), timeout=0.1)
                return
            except Full:
                continue
        raise StreamStopped()

    def delta(self, text):
        if self.first_delta:
            self.first_delta = False
            _logger.info("chat_first_delta request_id=%s duration_ms=%.2f",
                         request_id.get(), (perf_counter() - self.started) * 1000)
        self.emit("delta", {"text": text})


def stream_chat(run):
    stream = ChatStream()
    context = copy_context()

    def work():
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
        worker = Thread(target=context.run, args=(work,), daemon=True)
        try:
            worker.start()
        except BaseException:
            _slots.release()
            raise
        heartbeat = perf_counter()
        try:
            while True:
                try:
                    event, payload = stream.events.get_nowait()
                except Empty:
                    if perf_counter() - heartbeat >= 10:
                        yield ": keep-alive\n\n"
                        heartbeat = perf_counter()
                    await asyncio.sleep(0.025)
                    continue
                yield f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                if event != "delta":
                    return
        finally:
            stream.stopped.set()

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
