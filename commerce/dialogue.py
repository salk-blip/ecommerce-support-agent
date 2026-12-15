"""Track evidence-backed commerce slots and run bounded business actions."""

import re
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import BaseModel, Field, PrivateAttr
from sqlalchemy import select

from chat_store import save_chat_turn
from chat_stream import check_stream, current_stream
from concurrency import session_lock
from database import ChatMessage, SessionLocal
from errors import ServiceError
from schemas import KnowledgeReference
from slot_extractor import contains_secret
from state_manager import get_conversation_state
from . import confirmations
from .catalog import BUSINESS_TZ, SearchScope
from .interpretation import interpret
from .retrieval_routing import ORDER_REFERENCE
from .planning import ORDER_NUMBER, RESET, Turn, plan, needs_classification
from .models import Actor, CaseDraft, KIND_LABELS, STATUS_LABELS, OrderChange
from .telemetry import traced
from .synthesis import synthesize_answer


STAGE_TEXT = {
    "refund_pending": "已受理，正在等待退款渠道确认。", "preparing_return": "正在生成退货运单。",
    "awaiting_return": "请按退货指引寄回并保留凭证。", "awaiting_inspection": "退货已签收，正在等待验货。",
    "replacement_pending": "验货已通过，正在安排换货发出。", "manual_review": "已转交运营复核。",
}
MILESTONES = {
    "submit": "已提交", "auto_eligible": "自动审核通过", "auto_review": "待人工处理",
    "provider_label": "已生成退货运单", "provider_received": "退货已签收",
    "provider_inspection_ok": "验货通过", "provider_inspection_failed": "验货未通过",
    "provider_refunded": "退款已确认", "provider_sent": "换货已发出", "provider_failed": "供应商未受理",
    "reconcile": "供应商对账中", "approve": "审核通过", "receive_return": "退货已收到",
    "reject": "已驳回", "complete": "运营已登记完成",
}


class Answer(BaseModel):
    answer: str
    intent: str
    response_type: str
    knowledge_found: bool = False
    references: list[KnowledgeReference] = Field(default_factory=list)
    clarification: list[str] = Field(default_factory=list)
    confirmation: confirmations.Confirmation | None = None
    history_saved: bool = True
    evidence_id: str | None = None
    order_action: dict | None = None
    _synthesis_private: tuple[str, ...] = PrivateAttr(default=())


def clarify(turn, key, message, options=()):
    turn.count += 1
    turn.pending_slot = key
    turn.phase = "clarifying"
    return Answer(answer=message, intent=turn.intent, response_type="clarification", clarification=list(options))


def money(cents):
    return f"¥{cents / 100:.2f}"


def brief(case):
    status = "换货已发出" if case.status == "exchanged" and case.automation_stage == "completed" else STATUS_LABELS[case.status]
    label = f"售后单 {case.id}（{KIND_LABELS[case.kind]}）· {status}"
    parts = [label]
    if case.status == "refunded":
        parts.append("退款已确认，请在原支付渠道核对到账。")
    if case.status == "exchanged" and case.reference:
        parts.append(f"换货运单号：{case.reference}。")
    if case.public_note:
        parts.append(case.public_note)
    if case.automation_stage in STAGE_TEXT:
        parts.append(STAGE_TEXT[case.automation_stage])
    if case.return_tracking:
        parts.append(f"退货运单号：{case.return_tracking}。")
    if case.exception_reason:
        parts.append(case.exception_reason)
    checkpoints = [MILESTONES[step.action] for step in case.timeline if step.action in MILESTONES]
    if len(checkpoints) > 1:
        parts.append("处理记录：" + " → ".join(checkpoints))
    return "\n".join(parts)


def private_case_facts(case):
    return (case.public_note, case.exception_reason,
            f"换货运单号：{case.reference}" if case.reference else None,
            f"退货运单号：{case.return_tracking}" if case.return_tracking else None)


def run_action(turn, question, actor, session_id, db, client, conflict, *, handoff_context=None):
    def answer(text, *, status="business", evidence=None, private=()):
        result = Answer(answer=text, intent=turn.intent, response_type=status, evidence_id=evidence)
        result._synthesis_private = tuple(value for value in private if value)
        return result

    if conflict:
        return clarify(turn, "order", "检测到多个编号，请只发送要查询的一个订单号或售后单号。")
    if turn.intent == "clarify_intent":
        return clarify(turn, "intent", "请说明先办理哪一项需求，或补充具体问题。",
                       ["查询物流", "查询商品库存", "售后政策", "转人工"])
    if turn.intent == "unknown":
        return answer("暂时无法确认这个问题，请补充电商相关信息，或联系人工客服。", status="no_knowledge")
    if turn.intent == "confirmation_help":
        return answer("请在聊天下方的确认卡片操作。若卡片已经失效，可以重新发起申请。", status="notice")
    if turn.intent == "cancel_request":
        return answer("本会话尚未提交的确认请求已关闭。已提交的售后可以转人工处理。", status="notice")
    if turn.intent == "handoff":
        description = f"用户在客服会话 {session_id} 请求人工协助。"
        if handoff_context:
            description += f"\n最近问题：{handoff_context}"
        preview = confirmations.prepare(db, actor, session_id, "handoff",
                                        {"description": description},
                                        "创建人工客服工单，运营可以在后台跟进。")
        return Answer(answer="可以转人工，请确认是否创建工单。", intent=turn.intent,
                      response_type="confirmation", confirmation=preview)
    if turn.intent == "catalog":
        code = turn.value("sku")
        order_id = turn.value("order")
        order_skus = None
        if ORDER_REFERENCE.search(question) or order_id:
            if not order_id:
                return clarify(turn, "order", "请发送订单号，核对订单商品后再查询当前可售库存。")
            order = client.order(actor, order_id)
            order_skus = {item.sku for item in order.items}
            if code and code not in order_skus:
                return answer("该规格不属于此订单，请核对订单商品。")
        if not code and order_skus is None and not re.search(r"有哪些规格|可选规格|商品目录|全部库存", question):
            return clarify(turn, "sku", "请提供商品 SKU，例如「SKU SHIRT-01」，以查询实时规格和可售库存。")
        products = client.products(actor)
        selected = [p for p in products if p.active and (not code or p.sku == code)
                    and (order_skus is None or p.sku in order_skus)]
        lines = [f"{p.sku} · {p.name} · {p.color} {p.size} · {money(p.price_cents)} · "
                 + (f"可售 {p.available}" if p.stock_initialized else "库存待核实") for p in selected[:20]]
        return answer("\n".join(lines) or "没有找到相应的在售规格，可转人工核实。",
                      private=(field for product in selected[:20] for field in (product.name, product.color, product.size)))

    order_id, case_id = turn.value("order"), turn.value("case")
    if turn.intent == "progress":
        if case_id:
            case = client.case(actor, case_id)
            return answer(brief(case), evidence=case.id, private=private_case_facts(case))
        cases = client.cases(actor, order_id)
        if not cases:
            return answer("当前没有可查询的售后单。你可以查询申请资格，或转人工。")
        return answer("\n\n".join(brief(case) for case in cases[:5]), evidence=cases[0].id,
                      private=(value for case in cases[:5] for value in private_case_facts(case)))
    if not order_id:
        return clarify(turn, "order", "请发送订单号（OD- 开头）。可以在「我的订单」里复制。")
    order = client.order(actor, order_id)
    if turn.intent in {"cancel_order", "change_address", "change_spec"}:
        action = {"cancel_order": "cancel", "change_address": "address", "change_spec": "spec"}[turn.intent]
        if action not in order.allowed_actions:
            if action == "spec" and order.status in {"shipped", "in_transit", "delivered", "completed"}:
                return answer("订单已发货，如需更换规格，请申请换货或联系人工客服。")
            return answer("当前订单已交仓、正在售后或尚未接管库存，无法执行此操作。请查看订单或联系运营。")
        if action == "cancel":
            draft = OrderChange(action="cancel", expected_version=order.version)
            summary = client.change_preview(actor, order.id, draft)["summary"]
            preview = confirmations.prepare(db, actor, session_id, "order_change",
                                            {"order_id": order.id, "change": draft.model_dump()}, summary)
            return Answer(answer="已准备整单取消申请，请核对后确认。", intent=turn.intent,
                          response_type="confirmation", confirmation=preview)
        return Answer(answer="请打开下方表单填写收货地址。" if action == "address" else "请选择原商品和目标规格。",
                      intent=turn.intent, response_type="order_form",
                      order_action={"order_id": order.id, "action": action})
    if turn.intent == "order":
        items = "、".join(f"{item.name} ×{item.quantity}" for item in order.items)
        cancel = f"\n取消进度：{order.cancellation_status}" if order.cancellation_status else ""
        return answer(f"订单 {order.id} · {STATUS_LABELS[order.status]}\n{items}\n金额 {money(order.total_cents)}。{cancel}",
                      evidence=order.id, private=(item.name for item in order.items))
    if turn.intent == "tracking":
        if order.fulfillment_stage in {"held", "closed"} or order.status in {"cancelled", "completed"}:
            return answer(f"订单 {order.id} · {'暂停履约，退款结果确认中' if order.fulfillment_stage == 'held' else STATUS_LABELS[order.status]}",
                          evidence=order.id)
        if order.fulfillment:
            message = "退款完成，订单已关闭发货。" if order.fulfillment == "closed" else "退款处理中，订单已暂停发货。"
            return answer(f"订单 {order.id} · {message}", evidence=order.id)
        if not order.tracking:
            return answer(f"订单 {order.id} 当前是待发货，暂时没有运单。", evidence=order.id)
        tracking = order.tracking[-1]
        note = f"\n{tracking.note}" if tracking.note else ""
        return answer(f"订单 {order.id} · {STATUS_LABELS[tracking.status]}\n"
                      f"{tracking.carrier} · 运单号 {tracking.tracking_number}{note}", evidence=order.id,
                      private=(tracking.note, tracking.carrier, f"运单号 {tracking.tracking_number}"))

    sku = turn.value("sku")
    if not sku and len(order.items) == 1:
        sku = order.items[0].sku
    if not sku:
        return clarify(turn, "sku", "这个订单有多件商品，请选择要办理售后的商品。",
                       [f"SKU {item.sku}" for item in order.items])
    kind = turn.value("kind") or ("return_refund" if order.status in {"delivered", "completed"} else "refund")
    # A follow-up can inherit an explicitly chosen type without assigning one as user evidence.
    if "退换货" in question and turn.value("kind") is None:
        return clarify(turn, "kind", "请选择售后类型。", ["仅退款", "退货退款", "换货"])
    eligibility = client.eligibility(actor, order.id, sku, kind)
    label = KIND_LABELS[kind]
    if not eligibility.eligible:
        if not any(item.sku == sku for item in order.items):
            turn.slots.pop("sku", None)
        return answer(f"订单 {order.id} · {label}\n{eligibility.reason}", evidence=order.id)
    if turn.intent == "eligibility":
        return answer(f"订单 {order.id} · {label}\n{eligibility.reason} 如需继续，请告诉我你要申请{label}。",
                      evidence=order.id)
    reason = turn.value("reason")
    if not reason:
        return clarify(turn, "reason", f"请补充{label}原因，例如「因为商品不合适」。")
    replacement = turn.value("replacement_sku") if kind == "exchange" else None
    draft = CaseDraft(order_id=order.id, sku=sku, kind=kind, reason=reason, replacement_sku=replacement)
    amount = f" · 预计退款上限 {money(eligibility.amount_cents)}" if eligibility.amount_cents else ""
    summary = f"{order.id} · {sku} · {label}{amount}\n原因：{reason}"
    if replacement:
        summary += f"\n替换商品：{replacement}"
    preview = confirmations.prepare(db, actor, session_id, "after_sales", draft.model_dump(), summary)
    return Answer(answer=f"已准备{label}申请，请核对并确认提交。", intent=turn.intent, response_type="confirmation",
                  confirmation=preview, evidence_id=order.id)


class DialogueState(TypedDict):
    question: str
    turn: NotRequired[Turn]
    conflict: NotRequired[str | None]
    response: NotRequired[Answer]


@dataclass(frozen=True)
class DialogueContext:
    client: object
    knowledge: object
    actor: Actor
    session_id: str
    db: object
    saved: object
    track_context: bool
    use_model: bool
    previous_article: str | None = None


@traced("intent_rules")
def identify(state: DialogueState, runtime: Runtime[DialogueContext]):
    ctx = runtime.context
    saved = ctx.saved if ctx.track_context else None
    turn, conflict = plan(state["question"], saved)
    return {"turn": turn, "conflict": conflict}


def intent_route(state: DialogueState):
    if state["conflict"] or state["turn"].intent in {"handoff", "cancel_request", "confirmation_help", "unknown", "clarify_intent"}:
        return "interaction"
    if state["turn"].intent == "knowledge":
        return "knowledge"
    return "business"


def after_identification(state: DialogueState, runtime: Runtime[DialogueContext]):
    ctx = runtime.context
    if ctx.use_model and ctx.track_context and needs_classification(state["turn"], state["conflict"], ctx.saved):
        return "interpret"
    return intent_route(state)


@traced("intent_classification")
def interpret_turn(state: DialogueState, runtime: Runtime[DialogueContext]):
    ctx = runtime.context
    hint = interpret(getattr(ctx.knowledge, "provider", None), state["question"], ctx.saved)
    if hint is not None:
        turn, conflict = plan(state["question"], ctx.saved, hint)
        return {"turn": turn, "conflict": conflict}
    return {}


@traced("knowledge")
def knowledge_node(state: DialogueState, runtime: Runtime[DialogueContext]):
    ctx = runtime.context
    turn = state["turn"]
    question = state["question"]
    scope = None
    if order_id := turn.value("order"):
        try:
            order = ctx.client.order(ctx.actor, order_id)
        except ServiceError as error:
            if error.code != "ORDER_NOT_FOUND":
                raise
            turn.slots.pop("order", None)
            return {"turn": turn, "response": clarify(turn, "order", error.message)}
        selected_sku = turn.value("sku")
        order_skus = {item.sku for item in order.items}
        sku = selected_sku if selected_sku in order_skus else None
        if not selected_sku and len(order_skus) == 1:
            sku = next(iter(order_skus))
        purchased_at = datetime.fromisoformat(order.created_at)
        day = (purchased_at.astimezone(BUSINESS_TZ).date()
               if purchased_at.tzinfo else purchased_at.date())
        scope = SearchScope(order.merchant, order.channel, sku, day)
        question = ORDER_NUMBER.sub("", question)
    match = ctx.knowledge.match(question, model=ctx.use_model, scope=scope, previous_id=ctx.previous_article)
    if match:
        article, reference = match
        return {"response": Answer(answer=article.answer, intent="knowledge", response_type="knowledge",
                                   knowledge_found=True, references=[reference], evidence_id=article.id)}
    return {"response": Answer(answer="暂时没有找到相关信息。你可以补充问题，或发起人工协助。",
                               intent="unknown", response_type="no_knowledge")}


def interaction_node(state: DialogueState, runtime: Runtime[DialogueContext]):
    ctx = runtime.context
    handoff_context = None
    if state["turn"].intent == "handoff":
        previous = ctx.db.scalar(select(ChatMessage.content).where(
            ChatMessage.username == ctx.actor.username, ChatMessage.session_id == ctx.session_id,
            ChatMessage.role == "user",
        ).order_by(ChatMessage.id.desc()).limit(1))
        if previous and not contains_secret(previous):
            handoff_context = previous[:400]
    turn = state["turn"]
    answer = run_action(turn, state["question"], ctx.actor, ctx.session_id, ctx.db, ctx.client,
                        state["conflict"], handoff_context=handoff_context)
    return {"turn": turn, "response": answer}


@traced("business")
def business_node(state: DialogueState, runtime: Runtime[DialogueContext]):
    ctx = runtime.context
    turn = state["turn"]
    try:
        answer = run_action(turn, state["question"], ctx.actor, ctx.session_id, ctx.db, ctx.client, None)
    except ServiceError as error:
        if error.code not in ("ORDER_NOT_FOUND", "CASE_NOT_FOUND"):
            raise
        key = "order" if error.code == "ORDER_NOT_FOUND" else "case"
        turn.slots.pop(key, None)
        answer = clarify(turn, key, error.message)
    return {"turn": turn, "response": answer}


def build_graph():
    graph = StateGraph(DialogueState, context_schema=DialogueContext)
    graph.add_node("identify", identify)
    graph.add_node("interpret", interpret_turn)
    graph.add_node("knowledge", knowledge_node)
    graph.add_node("interaction", interaction_node)
    graph.add_node("business", business_node)
    graph.add_edge(START, "identify")
    routes = ["knowledge", "interaction", "business"]
    graph.add_conditional_edges("identify", after_identification, ["interpret", *routes])
    graph.add_conditional_edges("interpret", intent_route, routes)
    for node in routes:
        graph.add_edge(node, END)
    return graph.compile()


DIALOGUE_GRAPH = build_graph()


@traced("chat")
def respond(client, knowledge, actor: Actor, session_id, question, *, track_context=True, use_model=True):
    if contains_secret(question):
        return Answer(answer="请移除密码、验证码或密钥后再发送问题。", intent="unknown",
                      response_type="notice", history_saved=False)
    with session_lock((actor.username, session_id)), SessionLocal() as db:
        check_stream()
        saved = get_conversation_state(db, actor.username, session_id)
        if saved and saved.updated_at < datetime.now(timezone.utc) - timedelta(minutes=30):
            context_saved = None
        else:
            context_saved = saved
        previous_article = None
        if track_context and context_saved and context_saved.intent == "knowledge" and not RESET.match(question):
            previous = db.scalar(select(ChatMessage).where(
                ChatMessage.username == actor.username, ChatMessage.session_id == session_id,
                ChatMessage.role == "assistant",
            ).order_by(ChatMessage.id.desc()).limit(1))
            if previous and previous.evidence:
                refs = json.loads(previous.evidence.references_json)
                if refs:
                    previous_article = refs[0].get("source_id")
        db.close()  # Release the read transaction during business/model calls.
        result = DIALOGUE_GRAPH.invoke({"question": question}, context=DialogueContext(
            client, knowledge, actor, session_id, db, context_saved, track_context, use_model, previous_article,
        ))
        turn, response = result["turn"], result["response"]
        stream = current_stream.get()
        if use_model and not turn.high_confidence and response.response_type in {"knowledge", "business"}:
            db.close()
            answer = synthesize_answer(getattr(knowledge, "provider", None), intent=response.intent,
                                       grounded_facts=response.answer, private_facts=response._synthesis_private,
                                       stream=stream is not None)
            if answer is not None:
                response.answer = answer
        if turn.new_topic and response.confirmation is None:
            confirmations.supersede(db, actor.username, session_id)
        check_stream()
        save_chat_turn(db, actor.username, session_id, question, response.answer, saved, turn,
                       response_type=response.response_type, references=response.references)
        if stream and response.response_type not in ("clarification", "confirmation"):
            stream.delta(response.answer)
        return response
