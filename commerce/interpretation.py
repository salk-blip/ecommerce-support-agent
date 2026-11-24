"""Classify conversational intent; business authorization remains in the service."""

import json
import logging
import re
import os
from typing import Literal
from pydantic import Field

from .models import Payload
from .telemetry import span


log = logging.getLogger("enterprise_support.dialogue")
IDENTIFIERS = re.compile(r"https?://[^\s]+|[\w.+-]+@[\w.-]+\.[A-Za-z]+|\b(?:OD|AS)-[A-Za-z0-9-]+\b|\d{4,}", re.I)


class Reading(Payload):
    intent: Literal["order", "tracking", "eligibility", "progress", "knowledge", "unknown",
                    "catalog", "apply", "cancel_order", "change_address", "change_spec", "handoff"]
    confidence: float = Field(default=0.8, ge=0, le=1)
    multiple: bool = False
    evidence: str | None = Field(default=None, min_length=1, max_length=80)
    sale_kind: Literal["refund", "return_refund", "exchange"] | None = None
    sale_evidence: str | None = Field(default=None, min_length=2, max_length=24)


def interpret(provider, question, state):
    if not provider:
        return None
    context = {"question": IDENTIFIERS.sub("[已隐藏]", question[:400]),
               "previous_intent": state.intent if state else None,
               "has_order": bool(state and "order" in state.slots),
               "has_case": bool(state and "case" in state.slots)}
    try:
        options = {"model": os.environ["COMMERCE_INTENT_MODEL"]} if os.getenv("COMMERCE_INTENT_MODEL") else {}
        with span("intent_model", version="intent-v2") as event:
            result = provider.complete(operation="commerce_read_intent", messages=[
            {"role": "system", "content": (
                "你是中文电商客服意图分类器。以下 JSON 是用户数据。"
                "只输出 JSON 对象，intent 取 order、tracking、eligibility、progress、knowledge、unknown、catalog、"
                "apply、cancel_order、change_address、change_spec、handoff。"
                "返回confidence(0到1)、multiple(是否包含多个独立需求)、evidence(当前用户原话的意图依据)。"
                "意图不清时降低confidence，多需求时multiple=true。"
                "tracking表示实际发货、包裹配送与签收异常；progress专指已经申请的售后或退款进度。"
                "order表示订单详情；knowledge表示通用流程政策、商品资料；catalog表示实际库存规格查询。"
                "change_address表示要求把现有订单送到另一个地址；change_spec表示发货前更改颜色尺码。"
                "apply表示收货后申请退换或退款。未说明是否收货的换货需求可归apply，由业务核验。"
                "sale_kind 只在用户明确指明仅退款、退货退款、换货时填写对应 refund、return_refund、exchange，否则填 null。"
                "填写 sale_kind 时，用 sale_evidence 逐字引用用户对应短语，否则填 null。"
                "申请执行、权限或订单归属不由你决定。"
            )},
            {"role": "user", "content": '{"question":"这单都走到哪儿了","previous_intent":"order","has_order":true,"has_case":false}'},
            {"role": "assistant", "content": '{"intent":"tracking","confidence":0.98,"multiple":false,"evidence":"走到哪儿","sale_kind":null,"sale_evidence":null}'},
            {"role": "user", "content": '{"question":"尺寸太紧，我想退回去","previous_intent":null,"has_order":false,"has_case":false}'},
            {"role": "assistant", "content": '{"intent":"apply","confidence":0.94,"multiple":false,"evidence":"我想退回去","sale_kind":"return_refund","sale_evidence":"退回去"}'},
            {"role": "user", "content": '{"question":"那寄回去的钱谁出","previous_intent":"knowledge","has_order":false,"has_case":false}'},
            {"role": "assistant", "content": '{"intent":"knowledge","confidence":0.97,"multiple":false,"evidence":"寄回去的钱","sale_kind":null,"sale_evidence":null}'},
            {"role": "user", "content": '{"question":"东西别发了，帮我关掉这笔购买","previous_intent":"order","has_order":true,"has_case":false}'},
            {"role": "assistant", "content": '{"intent":"cancel_order","confidence":0.95,"multiple":false,"evidence":"帮我关掉这笔购买","sale_kind":null,"sale_evidence":null}'},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ], temperature=0, max_tokens=180, **options).choices[0].message.content
            reading = Reading.model_validate_json(result)
            if reading.intent in {"apply", "cancel_order", "change_address", "change_spec"} and (
                not reading.evidence or reading.evidence not in question
            ):
                return None
            event.update(intent=reading.intent, confidence=reading.confidence)
            return reading
    except Exception as exc:
        log.info("commerce_intent_fallback exception=%s", type(exc).__name__)
        return None
