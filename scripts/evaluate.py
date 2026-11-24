"""Compare scripted support conversations with and without persisted context."""

import argparse
import json
import logging
import os
import secrets
import sys
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]

CONVERSATIONS = [
    ("追问物流", ["查订单 {delivered}", "那这单的物流呢？"], "tracking", "SHIP-SIGNED"),
    ("反问后补订单", ["帮我查物流", "{transit}"], "tracking", "SHIP-TRANSIT"),
    ("询问何时发货", ["看看订单 {paid}", "这单什么时候发货？"], "tracking", "待发货"),
    ("物流转退货", ["帮我查 {delivered} 的物流", "那这单能退吗？"], "eligibility", "退货退款"),
    ("订单转仅退款", ["查订单 {paid}", "那能退吗？"], "eligibility", "仅退款"),
    ("运输中退款", ["这单 {transit} 到哪了", "那能退吗"], "eligibility", "可以提交"),
    ("显式纠正订单", ["查 {paid} 的物流", "改查 {transit}"], "tracking", "SHIP-TRANSIT"),
    ("否定原订单号", ["查 {paid} 的物流", "不是 {paid}，改查 {transit}"], "tracking", "SHIP-TRANSIT"),
    ("切换主题清空订单", ["查订单 {paid}", "换个话题，发票怎么开？", "那这单能退吗？"], "eligibility", "请发送订单号"),
    ("仅退款补原因", ["查订单 {paid}", "我要申请仅退款", "因为下错单了"], "apply", "确认提交"),
    ("退货退款补原因", ["查询订单 {delivered}", "申请退货退款", "尺码不合适"], "apply", "确认提交"),
    ("换货明确类型", ["查询订单 {delivered}", "申请换货，因为尺码偏小"], "apply", "准备换货申请"),
    ("多商品选择", ["给 {multi} 申请退货退款", "SKU FABRIC-02", "因为买错尺寸"], "apply", "确认提交"),
    ("多个编号澄清", ["查订单 {paid} 和 {transit}"], "order", "请只发送"),
    ("售后查询", ["查售后单 {case}"], "progress", "已提交"),
    ("尚不可退货", ["查订单 {paid}", "那这单可以退货退款吗？"], "eligibility", "尚未签收"),
    ("拒绝跨账号查询", ["查订单 {other}"], "order", "没有找到"),
    ("用户请求人工", ["可以转人工客服吗"], "handoff", "确认是否创建工单"),
    ("用户撤销申请", ["查订单 {paid}", "我要申请退款，因为买错了", "取消售后"], "cancel_request", "确认请求已关闭"),
    ("无答案转人工提示", ["银河客船什么时候起飞"], "unknown", "没有找到相关信息"),
]

HOLDOUT = [
    ("签收代收口语", ["页面显示有人替我签收，包裹不在我手上。"], "knowledge", "logistics-delay"),
    ("衣物大小口语", ["肩膀比较宽，这种上衣要怎么挑大小？"], "knowledge", "product-size"),
    ("活动券口语", ["下单时折扣券怎么选不上？"], "knowledge", "promotion-coupon"),
    ("成分口语", ["我想知道唇膏里都加了哪些东西"], "knowledge", "product-spec"),
    ("电子票据口语", ["公司报销要一张电子票据，有办法开吗？"], "knowledge", "invoice-apply"),
    ("无答案近邻", ["怎样用购物盒给鹦鹉搭鸟巢"], "unknown", "没有找到相关信息"),
    ("追加物流追问", ["看看订单 {transit}", "这单现在到哪个站了？"], "tracking", "SHIP-TRANSIT"),
    ("否定错误编号", ["查订单 {paid}", "不是 {paid}，是 {other}，查订单"], "order", "没有找到"),
    ("规格带入申请", ["查看订单 {delivered}", "我要申请换货，换成 SKU FABRIC-02，因为尺寸太小"],
     "apply", "替换商品：FABRIC-02"),
    ("明确不符合售后状态", ["查询订单 {delivered}", "这单可以仅退款吗？"], "eligibility", "已签收"),
    ("先确认后执行", ["查订单 {paid}", "我要申请仅退款，因为买错了", "确认"], "confirmation_help", "确认卡片"),
    ("带订单的人工请求", ["查物流 {transit}", "我需要人工客服"], "handoff", "创建工单"),
]


def make_orders(service):
    from commerce.models import Actor, CaseDraft, OrderDraft, ProductDraft, TrackingDraft

    admin = Actor(username="eval-ops", role="admin")
    buyer = Actor(username="eval-buyer", role="user")
    from commerce.models import StockAdjustment, OrderEvent
    for sku in ("FABRIC-01", "FABRIC-02", "APPLIANCE-01"):
        service.save_product(admin, ProductDraft(sku=sku, name=f"评测商品 {sku}", category="服饰", price_cents=12000))
        service.stock(admin, sku, StockAdjustment(on_hand=100, expected_version=0, reason="隔离评测库存"), uuid4().hex)

    def order(*skus, owner=buyer.username):
        return service.create_order(admin, OrderDraft(owner=owner, items=[{"sku": sku, "quantity": 1} for sku in skus]))

    def tracking(record, status, tracking_number):
        service.order_event(admin, record.id, OrderEvent(action="pick", expected_version=record.version))
        for step in ["shipped", "in_transit", "delivered"][:["shipped", "in_transit", "delivered"].index(status) + 1]:
            record = service.add_tracking(admin, record.id, TrackingDraft(
                carrier="评测承运商", tracking_number=tracking_number, status=step,
            ))
        return record

    delivered = tracking(order("FABRIC-01"), "delivered", "SHIP-SIGNED")
    transit = tracking(order("APPLIANCE-01"), "in_transit", "SHIP-TRANSIT")
    paid = order("FABRIC-01")
    multi = tracking(order("FABRIC-01", "FABRIC-02"), "delivered", "SHIP-MULTI")
    case_order = order("FABRIC-02")
    case = service.submit(buyer, CaseDraft(order_id=case_order.id, sku="FABRIC-02",
                                          kind="refund", reason="购买重复"), uuid4().hex)
    return buyer, dict(delivered=delivered.id, transit=transit.id, paid=paid.id,
                       multi=multi.id, case=case.id, other=order("FABRIC-01", owner="another-buyer").id)


def evaluate(service, knowledge, cases, *, context, model, holdout=False):
    from commerce.dialogue import respond
    from commerce.confirmations import decide
    from commerce.catalog import DEFAULT_CORPUS, load

    actor, fixture = cases
    article_categories = {article.id: article.category for article in load(DEFAULT_CORPUS)[0]}
    corpus = json.loads((ROOT / "model_evaluation" / "commerce_cases.json").read_text(encoding="utf-8"))
    results = []

    def run(label, category, questions, expected_intent, *, article=None, contains=None):
        session = uuid4().hex
        started = perf_counter()
        answers = [respond(service, knowledge, actor, session, question.format(**fixture),
                           track_context=context, use_model=model) for question in questions]
        last = answers[-1]
        intent_ok = last.intent == expected_intent
        outcome = last.answer + (last.confirmation.summary if last.confirmation else "")
        success = intent_ok and (last.evidence_id == article if article else contains in outcome)
        transferred = False
        if expected_intent == "handoff" and last.confirmation and last.confirmation.kind == "handoff":
            confirmed = decide(service, actor, last.confirmation.id, True)
            transferred = bool(confirmed.result and confirmed.result.get("ticket_id"))
            success = success and transferred
        results.append({
            "name": label, "category": category, "turns": len(answers), "intent_correct": intent_ok,
            "success": success, "handoff_offered": any(answer.response_type == "confirmation" and
                                                       answer.intent == "handoff" for answer in answers),
            "handoff_created": transferred, "elapsed_ms": round((perf_counter() - started) * 1000, 2),
            "actual_intent": last.intent, "expected_intent": expected_intent,
            "actual_evidence": last.evidence_id if category != "业务对话" else None,
            "expected_evidence": article, "expected_outcome": contains,
        })

    if holdout:
        for label, questions, intent, target in HOLDOUT:
            run(label, article_categories[target] if intent == "knowledge" else "业务对话", questions, intent,
                article=target if intent == "knowledge" else None, contains=None if intent == "knowledge" else target)
        return results
    for article, questions in corpus.items():
        for question in questions:
            run(question, article_categories[article], [question], "knowledge", article=article)
    for label, questions, intent, text in CONVERSATIONS:
        run(label, "业务对话", questions, intent, contains=text)
    return results


def summarize(results):
    from model_evaluation.metrics import fraction, latency

    groups = defaultdict(list)
    for item in results:
        groups[item["category"]].append(item)
    return dict(
        intent_accuracy=fraction(row["intent_correct"] for row in results),
        scenario_resolution=fraction(row["success"] for row in results),
        handoff_offer_rate=fraction(row["handoff_offered"] for row in results),
        actual_handoff_rate=fraction(row["handoff_created"] for row in results),
        average_rounds=round(sum(row["turns"] for row in results) / len(results), 2),
        duration=latency(row["elapsed_ms"] for row in results),
        by_category={category: fraction(row["success"] for row in rows) for category, rows in groups.items()},
    )


def markdown(report):
    baseline, agent = report["stateless_baseline"], report["agent"]
    def percent(metric):
        return f"{metric['correct']}/{metric['total']}（{metric['rate']:.0%}）"

    lines = [
        "# 电商客服离线评测", "",
        f"运行模式为{report['mode']}。两组使用同一套知识、业务数据和问题。基线禁用会话状态，电商 Agent 启用状态继承。", "",
        "| 指标 | 无状态基线 | 电商 Agent |", "| --- | ---: | ---: |",
    ]
    for key, label in (("intent_accuracy", "末轮意图准确率"), ("scenario_resolution", "场景解决率"),
                       ("actual_handoff_rate", "实际创建人工工单的场景占比")):
        lines.append(f"| {label} | {percent(baseline[key])} | {percent(agent[key])} |")
    lines += [f"| 平均输入轮次 | {baseline['average_rounds']} | {agent['average_rounds']} |",
              f"| P95 场景处理耗时（毫秒） | {baseline['duration']['p95_ms']:.1f} | {agent['duration']['p95_ms']:.1f} |", "",
              "场景解决指命中预期知识条目，或对话末轮出现预期业务结果。平均轮次使用固定脚本的输入轮次。"
              "转人工口径为测试中明确请求转人工并确认后，实际建单成功的场景数除以总场景数。", "",
              "## 分类结果", "", "| 分类 | 无状态基线 | 电商 Agent |", "| --- | ---: | ---: |"]
    for category, score in agent["by_category"].items():
        lines.append(f"| {category} | {percent(baseline['by_category'][category])} | {percent(score)} |")
    lines += ["", "## 电商 Agent 未通过的场景", ""]
    failures = [row for row in report["agent_cases"] if not row["success"]]
    if failures:
        lines += [f"- {item['name']}（{item['category']}），期望 {item['expected_evidence'] or item['expected_outcome']}，"
                  f"实际意图 {item['actual_intent']}"
                  + (f"、知识条目 {item['actual_evidence']}" if item["actual_evidence"] else "") for item in failures]
    else:
        lines.append("本轮固定用例全部通过。")
    lines += ["", "## 独立留出集和检索对照", "",
              "| 运行组 | 场景数 | 末轮意图正确 | 场景通过 | P95 处理耗时（毫秒） |",
              "| --- | ---: | ---: | ---: | ---: |"]
    comparisons = report["retrieval_comparison"]
    for label, data in comparisons.items():
        lines.append(f"| {label} | {data['scenario_resolution']['total']} | {percent(data['intent_accuracy'])} | "
                     f"{percent(data['scenario_resolution'])} | {data['duration']['p95_ms']:.1f} |")
    lines += ["", "检索对照使用同一批留出题并开启状态继承。下面列出各组仍未通过的题目。", ""]
    for label, rows in report["holdout_cases"].items():
        missed = [row["name"] for row in rows if not row["success"]]
        lines.append(f"- **{label}**{'，' + '、'.join(missed) if missed else '全部通过'}")
    lines += ["", "评测使用独立 SQLite 和自编用例，结果仅适用于这套固定输入。", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "reports")
    parser.add_argument("--model", action="store_true", help="显式使用本地环境中的模型服务重排公开文章")
    parser.add_argument("--hybrid", action="store_true", help="对同一留出集额外运行真实 Chroma 混合检索")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    for name in ("APP_DATABASE_URL", "COMMERCE_DATABASE_URL"):
        os.environ.pop(name, None)
    with TemporaryDirectory(prefix="commerce-eval-") as temp:
        root = Path(temp)
        os.environ.update(PYTHON_DOTENV_DISABLED="1", APP_ISOLATED="true",
                          APP_DB_PATH=str(root / "support.db"), JWT_SECRET_KEY=secrets.token_urlsafe(40))
        logging.getLogger("enterprise_support").setLevel(logging.WARNING)
        from fastapi.testclient import TestClient
        from commerce.client import CommerceClient
        from commerce.gateway import _model
        from commerce.knowledge import Knowledge
        from commerce.repository import Repository
        from commerce_service import create_app
        from database import engine, init_db
        import ticket

        sdk, provider = _model() if args.model else (None, None)
        if args.model and provider is None:
            parser.error("--model 需要通过环境变量配置模型")
        key = secrets.token_urlsafe(40)
        try:
            init_db()
            ticket.init_db()
            with TestClient(create_app(Repository(root / "commerce.db", 15), key)) as server:
                service = CommerceClient(server, key)
                knowledge = Knowledge(provider, mode="lexical")
                cases = make_orders(service)
                baseline = evaluate(service, knowledge, cases, context=False, model=args.model)
                agent = evaluate(service, knowledge, cases, context=True, model=args.model)
                holdout = {"词面检索": evaluate(service, knowledge, cases, context=True, model=args.model, holdout=True)}
                if args.hybrid:
                    hybrid = Knowledge(provider, mode="hybrid")
                    if hybrid.version != knowledge.version:
                        raise RuntimeError("必须使用同一知识版本比较检索")
                    holdout["混合检索"] = evaluate(service, hybrid, cases, context=True, model=args.model, holdout=True)
                    if not hybrid.vector_hits or hybrid.vector_errors:
                        raise RuntimeError("混合检索未成功应用到全部相关用例")
        finally:
            engine.dispose()
            if sdk is not None:
                sdk.close()
    report = {"mode": "模型重排" if args.model else "离线词面重排",
              "stateless_baseline": summarize(baseline), "agent": summarize(agent),
              "stateless_cases": baseline, "agent_cases": agent, "knowledge_version": knowledge.version,
              "retrieval_comparison": {mode: summarize(rows) for mode, rows in holdout.items()},
              "holdout_cases": holdout}
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "evaluation.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    (args.output / "evaluation.md").write_text(markdown(report), encoding="utf-8")
    print(json.dumps(report["agent"], ensure_ascii=False))


if __name__ == "__main__":
    main()
