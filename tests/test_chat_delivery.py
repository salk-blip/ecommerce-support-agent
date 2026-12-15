import asyncio
from threading import BoundedSemaphore
from types import SimpleNamespace

import pytest

import chat_stream
from commerce.planning import needs_classification, plan
from commerce.synthesis import synthesize_answer
from llm.base import Choice, Completion, Message


def test_classification_fast_path_is_limited_to_unambiguous_queries():
    for text in ("订单号在哪里？", "查物流 OD-ABCD"):
        assert not needs_classification(*plan(text, None))
    for text in ("东西走到哪了", "查物流 OD-ABCD，顺便看看能不能退"):
        assert needs_classification(*plan(text, None))


def test_synthesis_buffers_model_output_and_preserves_protected_facts(monkeypatch):
    monkeypatch.setenv("COMMERCE_SYNTHESIS_ENABLED", "true")
    note = "收货备注：测试地址"
    values = ("OD-ABCD", "AS-ABCD", "SKU TEST-SHIRT", "¥98.00", "运单号 SF-A123", note)
    facts = "；".join(values) + "。"
    seen_inputs = []

    def stream_text(*, on_delta, messages, **kwargs):
        seen_inputs.extend(messages)
        masked = messages[-1]["content"].split("核验事实：\n", 1)[1]
        reply = "为你整理了以下信息：\n" + masked.replace("；", "\n- ")
        on_delta(reply[:10])
        on_delta(reply[10:])
        return Completion((Choice(Message(reply)),))

    answer = synthesize_answer(SimpleNamespace(stream_text=stream_text), intent="order",
                               grounded_facts=facts, private_facts=(note,), stream=True)
    assert answer == "为你整理了以下信息：\n" + "\n- ".join(values) + "。"
    assert all(value not in str(seen_inputs) for value in values)


@pytest.mark.parametrize("generated", [
    "订单已发货。", "订单〔事实-2〕，金额〔事实-1〕。",
    "订单〔事实-1〕，金额〔事实-2〕，退款 100 元。",
    "订单〔事实-1〕，金额〔事实-2〕〔事实-2〕。",
])
def test_synthesis_rejects_missing_reordered_invented_or_repeated_facts(monkeypatch, generated):
    monkeypatch.setenv("COMMERCE_SYNTHESIS_ENABLED", "true")

    def complete(**kwargs):
        return Completion((Choice(Message(generated)),))

    assert synthesize_answer(SimpleNamespace(complete=complete), intent="order",
                             grounded_facts="订单 OD-ABCD 金额 ¥98.00。") is None


def test_synthesis_disabled_by_default(monkeypatch):
    monkeypatch.delenv("COMMERCE_SYNTHESIS_ENABLED", raising=False)
    calls = []
    assert synthesize_answer(SimpleNamespace(complete=lambda **kwargs: calls.append(kwargs)),
                             intent="order", grounded_facts="订单 OD-ABCD") is None
    assert calls == []


def test_disconnect_stops_worker_and_returns_stream_slot(monkeypatch):
    slots = BoundedSemaphore(1)
    monkeypatch.setattr(chat_stream, "_slots", slots)

    def run():
        stream = chat_stream.current_stream.get()
        stream.delta("首段")
        if not stream.stopped.wait(timeout=2):
            raise AssertionError("stream did not signal cancellation")
        chat_stream.check_stream()

    async def check():
        iterator = chat_stream.stream_chat(run).body_iterator
        assert "首段" in await asyncio.wait_for(anext(iterator), timeout=2)
        await iterator.aclose()
        assert await asyncio.to_thread(slots.acquire, True, 2)
        slots.release()

    asyncio.run(check())
