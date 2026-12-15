"""Extract entities, select an intent and merge evidence-backed slots."""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from typing import Callable
from slot_extractor import ExtractedSlot
from .retrieval_routing import business_read_intent
from .entity_extraction import CASE_NUMBER, ORDER_NUMBER, extract_entities


RESET = re.compile(r"^(?:换个话题|换个问题|重新开始|先不管|另外|对了)[，,。！？!？:：\s]*")
CORRECTION = re.compile(r"其实|改查|换查|查错|不是|别查|不要查")
AFTER_SALES = re.compile(r"退货退款|退换货|退款|退货|换货|能退|给我退|帮我退|想退|要退")
APPLY = re.compile(r"^(?:请)?(?:直接)?(?:帮我|给我|我要|我想)[^。！？,，]{0,42}(?:退|换)|(?:申请|提交|发起|办理)[^。！？,，]{0,35}(?:退款|退货|换货|售后)|退一下|换一下")
PROGRESS = re.compile(r"售后.{0,6}(?:进度|状态|结果|处理|到哪)|(?:退款|退货退款|换货).{0,6}(?:进度|状态|结果|处理到哪)|退了吗|退了没|审核了吗|审核通过了吗|处理到哪")
TRACKING = re.compile(r"物流|快递|配送|运单|发货|运输|签收|到哪了|到哪里|到哪个站|在路上|到了吗|什么时候到|多久到")
ORDER_QUERY = re.compile(r"(?:查|看|查询|核实).{0,9}订单|订单.{0,7}(?:状态|详情|信息)|这(?:个)?单.{0,5}(?:什么|详情)")
FAQ = re.compile(r"订单号(?:在哪|怎么找|怎么看)|(?:怎么找|怎么查|哪里看)订单号|怎么(?:查物流|退款|退货|换货)|退款(?:到账|多久到账|什么时候到|时间)|退货规则|换货规则|退款规则|优惠券|尺码|发票|改地址|改收货|修改地址|取消订单")
GUIDE = re.compile(r"怎么|怎样|如何|流程|规则|方式|地址|用什么|要不要|在哪|去向|到账|寄回")
PAYMENT_ISSUE = re.compile(r"(?:扣款|付款|支付).{0,18}(?:没有更新|未更新|没更新|没显示|未显示|重复)")
HANDOFF = re.compile(r"转人工|人工客服|人工处理|找人工|请人工")
CONFIRM_WORD = re.compile(r"^(?:好的|好|是|我同意|确认|提交|取消)[。！!\s]*$")
AFTER_INTENTS = {"eligibility", "apply"}
MULTIPLE = re.compile(r"顺便|另外|以及|同时|再(?:查|问)|[，,；;。！？!?].+")
FAST_QUERIES = {
    "knowledge": re.compile(r"(?:请问)?\s*(?:订单号(?:在哪里|在哪|怎么找|怎么看)|怎么(?:查物流|退款|退货|换货)|退货规则|换货规则|退款规则)"),
    "tracking": re.compile(rf"(?:帮我)?(?:查(?:一下)?|查询|看(?:一下)?)\s*(?:物流\s*{ORDER_NUMBER.pattern}|{ORDER_NUMBER.pattern}\s*物流)", re.I),
    "order": re.compile(rf"(?:帮我)?(?:查(?:一下)?|查询|看(?:一下)?)\s*(?:订单\s*)?{ORDER_NUMBER.pattern}(?:\s*(?:订单)?(?:状态|详情|信息))?", re.I),
    "progress": re.compile(rf"(?:(?:帮我)?查(?:询|一下)?\s*)?(?:售后(?:进度|状态)?\s*)?{CASE_NUMBER.pattern}(?:\s*(?:售后)?(?:进度|状态))?", re.I),
    "catalog": re.compile(r"(?:全部库存|商品目录|有哪些规格|(?:查询?|看)?\s*SKU\s*[：:= ]*[A-Z0-9][-A-Z0-9]{1,31}\s*(?:库存|有货吗))", re.I),
}


@dataclass
class Turn:
    topic_id: str
    start_id: int | None
    intent: str
    slots: dict[str, ExtractedSlot]
    new_topic: bool
    phase: str = "answered"
    pending_slot: str | None = None
    count: int = 0
    source_id: int | None = None
    patch_keys: set[str] = field(default_factory=set)
    unrouted: bool = False
    high_confidence: bool = False

    def value(self, name):
        slot = self.slots.get(name)
        return slot.value if slot else None

    def put(self, name, value, evidence):
        self.slots[name] = ExtractedSlot(
            value=value, evidence=evidence, source_message_id=1, source_kind="user_text",
            correction=name in self.slots and self.slots[name].value != value,
        )
        self.patch_keys.add(name)


@dataclass
class PlanningContext:
    asks_change_how: object
    asks_order_policy: object
    cases: dict
    changed: bool
    followup: str | None
    is_apply: object
    is_faq: object
    is_handoff: object
    kind: object
    live_read: object
    orders: dict
    pending: str | None
    personal: bool
    question: str
    reason: object
    replacement: object
    sku: object
    state: object
    unrouted: bool = False


def prepare_context(question, state):
    if state and state.updated_at < datetime.now(timezone.utc) - timedelta(minutes=30):
        state = None
    entities = extract_entities(question)
    orders, cases = entities.orders, entities.cases
    sku, replacement = entities.sku, entities.replacement
    reason, kind = entities.reason, entities.kind
    current_order = state.slots.get('order', {}).get('value') if state else None
    current_case = state.slots.get('case', {}).get('value') if state else None
    changed = bool(
        RESET.match(question)
        or orders and (next(iter(orders)) != current_order or current_case is not None)
        or cases and next(iter(cases)) != current_case
        or CORRECTION.search(question) and not orders and ORDER_NUMBER.search(question)
    )
    pending = state.pending_slot if state and (not (changed and RESET.match(question))) else None
    followup = state.intent if state and (not (changed and RESET.match(question))) else None
    personal = bool(orders or cases or re.search('这单|那单|这笔|刚才|该订单|我的.{0,6}(?:物流|快递)', question))
    is_handoff = HANDOFF.search(question)
    asks_how = re.search('^(?:怎么|怎样|如何)|(?:申请|办理).{0,10}(?:流程|规则|需要什么)', question)
    asks_change_how = asks_how or (not personal and re.search('怎么|如何|找谁|可以|要查|吗[？?]?$', question))
    is_apply = not asks_how and bool(APPLY.search(question) or '申请售后' in question)
    public_topic = not personal and (not is_apply)
    is_faq = public_topic and (FAQ.search(question) or PAYMENT_ISSUE.search(question) or (AFTER_SALES.search(question) and GUIDE.search(question)))
    asks_order_policy = bool(not cases and (orders or (personal and current_order and (not changed))) and re.search('政策|规则|条款|(?:怎么|如何)(?:申请|办理)', question))
    live_read = business_read_intent(question)
    return PlanningContext(
        asks_change_how=asks_change_how,
        asks_order_policy=asks_order_policy,
        cases=cases,
        changed=changed,
        followup=followup,
        is_apply=is_apply,
        is_faq=is_faq,
        is_handoff=is_handoff,
        kind=kind,
        live_read=live_read,
        orders=orders,
        pending=pending,
        personal=personal,
        question=question,
        reason=reason,
        replacement=replacement,
        sku=sku,
        state=state,
    )


@dataclass(frozen=True)
class IntentRule:
    priority: int
    name: str
    matches: Callable[[PlanningContext], object]
    intent: Callable[[PlanningContext], str]


# Unique priorities make conflict resolution explicit and testable.
RULES = (
    IntentRule(
        10, 'live_business',
        lambda c: c.live_read and (not c.is_apply) and (not c.is_handoff) and (not re.search('改地址|改收货|改规格|取消订单', c.question)),
        lambda c: c.live_read,
    ),
    IntentRule(
        20, 'cancel_request',
        lambda c: re.search('取消售后|取消申请|不申请|不用退|不要退款|不想退', c.question),
        lambda c: 'cancel_request',
    ),
    IntentRule(
        30, 'cancel_order',
        lambda c: re.search('取消(?:这笔|这个|这|该)?订单|取消这单|撤销订单', c.question) and (not c.asks_change_how),
        lambda c: 'cancel_order',
    ),
    IntentRule(
        40, 'change_address',
        lambda c: re.search('改(?:收货)?地址|改寄|修改(?:收货)?地址', c.question) and (not c.asks_change_how),
        lambda c: 'change_address',
    ),
    IntentRule(
        50, 'change_spec',
        lambda c: re.search('改规格|改尺码|改颜色|换大一码|换小一码|换成.*SKU', c.question) and (not c.asks_change_how) and (not c.is_apply) and (c.followup != 'apply'),
        lambda c: 'change_spec',
    ),
    IntentRule(
        60, 'pending_order',
        lambda c: c.orders and c.pending == 'order' and (c.followup in {'cancel_order', 'change_address', 'change_spec', 'catalog'}),
        lambda c: c.followup,
    ),
    IntentRule(
        70, 'confirmation_help',
        lambda c: CONFIRM_WORD.fullmatch(c.question),
        lambda c: 'confirmation_help',
    ),
    IntentRule(
        80, 'handoff',
        lambda c: c.is_handoff and (not re.search('怎样|怎么|如何', c.question)),
        lambda c: 'handoff',
    ),
    IntentRule(
        90, 'progress',
        lambda c: c.cases or PROGRESS.search(c.question),
        lambda c: 'progress',
    ),
    IntentRule(
        100, 'apply',
        lambda c: c.is_apply,
        lambda c: 'apply',
    ),
    IntentRule(
        110, 'apply',
        lambda c: c.replacement and c.followup == 'apply' and (not c.changed),
        lambda c: 'apply',
    ),
    IntentRule(
        120, 'apply',
        lambda c: c.pending == 'reason' and (c.reason or not re.search('[？?]|怎么|如何|为何|什么|到哪|物流|发票|订单|进度', c.question)) and (len(c.question) >= 2),
        lambda c: 'apply',
    ),
    IntentRule(
        130, 'knowledge',
        lambda c: c.asks_order_policy,
        lambda c: 'knowledge',
    ),
    IntentRule(
        140, 'knowledge',
        lambda c: c.is_faq,
        lambda c: 'knowledge',
    ),
    IntentRule(
        150, 'after_sales',
        lambda c: AFTER_SALES.search(c.question),
        lambda c: 'apply' if c.pending == 'kind' and c.followup == 'apply' else 'eligibility',
    ),
    IntentRule(
        160, 'tracking',
        lambda c: TRACKING.search(c.question) and (c.personal or re.search('帮我|查一下|到哪|什么时候发货|到了吗|发货了吗', c.question)),
        lambda c: 'tracking',
    ),
    IntentRule(
        170, 'order_lookup',
        lambda c: ORDER_QUERY.search(c.question) or c.orders,
        lambda c: c.followup if c.orders and c.followup in AFTER_INTENTS | {'tracking', 'progress'} and (c.pending == 'order' or CORRECTION.search(c.question)) else 'order',
    ),
    IntentRule(
        180, 'pending_sku',
        lambda c: c.pending == 'sku' and (c.sku or re.fullmatch('[A-Za-z0-9][-A-Za-z0-9]{1,31}', c.question)),
        lambda c: c.followup or 'eligibility',
    ),
)
assert len({rule.priority for rule in RULES}) == len(RULES)


def select_intent(c, hint=None):
    matched = next((rule for rule in sorted(RULES, key=lambda item: item.priority) if rule.matches(c)), None)
    intent = matched.intent(c) if matched else "knowledge"
    c.unrouted = matched is None
    if matched and matched.priority == 20:
        c.changed = True
    elif matched and matched.priority == 80:
        c.changed = True
    elif matched and matched.priority == 120:
        c.reason = c.reason or re.match('[^。！？\\n]{2,300}', c.question)
    elif matched and matched.priority == 140:
        c.changed = True
    elif matched and matched.priority == 180:
        c.sku = c.sku or re.match('([A-Za-z0-9][-A-Za-z0-9]{1,31})', c.question)
    if hint is not None and intent not in {"confirmation_help", "cancel_request", "handoff"}:
        if hint.confidence < 0.75 or hint.multiple:
            return "clarify_intent"
        proposed = hint.intent
        writes = {"apply", "cancel_order", "change_address", "change_spec"}
        if proposed in writes and (not hint.evidence or hint.evidence not in c.question):
            return "clarify_intent"
        intent = proposed
        if hint.sale_kind and hint.sale_evidence and hint.sale_evidence in c.question:
            c.kind = (hint.sale_kind, hint.sale_evidence)
        c.changed = intent in {"knowledge", "unknown"}
    elif c.unrouted:
        c.changed = True
    return intent


def assemble_turn(c, intent):
    keep = c.state and (not c.changed)
    slots = {key: ExtractedSlot.model_validate(value) for key, value in c.state.slots.items()} if keep else {}
    turn = Turn(
        topic_id=c.state.topic_id if keep else str(uuid4()),
        start_id=c.state.topic_start_message_id if keep else None,
        intent=intent, slots=slots, new_topic=bool(c.changed or not c.state),
        count=c.state.clarification_count if keep and c.followup == intent else 0,
        unrouted=c.unrouted,
    )
    if len(c.orders) > 1 or len(c.cases) > 1 or (c.orders and c.cases):
        return (turn, 'identifier')
    if c.orders:
        turn.put('order', *next(iter(c.orders.items())))
    if c.cases:
        turn.put('case', *next(iter(c.cases.items())))
    if c.sku:
        turn.put('sku', c.sku.group(1).upper(), c.sku.group(1))
    if c.kind:
        turn.put('kind', *c.kind)
    if c.replacement and (turn.value('kind') == 'exchange' or (turn.intent == 'apply' and c.followup == 'apply')):
        turn.put('replacement_sku', c.replacement.group(1).upper(), c.replacement.group(1))
    if c.reason and intent == 'apply':
        text = c.reason.group(c.reason.lastindex or 0).strip()
        if len(text) >= 2:
            turn.put('reason', text, text)
    if intent == 'apply' and (not (c.followup == 'apply' and c.pending)) and (not c.reason):
        turn.slots.pop('reason', None)
    return (turn, None)


def plan(question, state, hint=None):
    context = prepare_context(question, state)
    intent = select_intent(context, hint)
    turn, conflict = assemble_turn(context, intent)
    pattern = FAST_QUERIES.get(intent)
    turn.high_confidence = bool(pattern and not turn.unrouted and not conflict
                                and pattern.fullmatch(question.rstrip("？?。！! ")))
    if MULTIPLE.search(question):
        turn.high_confidence = False
    return turn, conflict


def needs_classification(turn, conflict=None, saved=None):
    return (not conflict and not turn.high_confidence and not (saved and saved.pending_slot)
            and turn.intent not in {"confirmation_help", "cancel_request", "handoff"})
