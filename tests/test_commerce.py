from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

import auth
from commerce.client import CommerceUnavailable


PASSWORD = "local-commerce-test-password"


def good(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def login(api, username):
    user = good(api.post("/auth/login", data={"username": username, "password": PASSWORD}))
    return {"Authorization": "Bearer " + user["access_token"]}


@pytest.fixture(scope="session")
def headers(client):
    api, _ = client
    auth.create_admin_user("ops", PASSWORD)
    for name in ("alice", "bob"):
        good(api.post("/auth/register", json={"username": name, "password": PASSWORD}), 201)
    return {name: login(api, name) for name in ("ops", "alice", "bob")}


@pytest.fixture
def order(client, headers):
    api, _ = client

    def create(owner="alice", status=None, multi=False):
        products = 2 if multi else 1
        items = []
        for idx in range(products):
            sku = "TEST-" + uuid4().hex[:8].upper()
            good(api.put("/ops/products", headers=headers["ops"], json={
                "sku": sku, "name": f"测试商品 {idx + 1}", "category": "服饰", "price_cents": 9800 + idx * 100,
            }))
            good(api.put(f"/ops/products/{sku}/stock", headers=headers["ops"] | {"Idempotency-Key": uuid4().hex},
                         json={"on_hand": 100, "expected_version": 0, "reason": "隔离测试期初库存"}))
            items.append({"sku": sku, "quantity": 1})
        record = good(api.post("/ops/orders", headers=headers["ops"], json={"owner": owner, "items": items}), 201)
        if status:
            record = good(api.post(f"/ops/orders/{record['id']}/events", headers=headers["ops"],
                                   json={"action": "pick", "expected_version": record["version"]}))
            for step in ["shipped", "in_transit", "delivered"][:["shipped", "in_transit", "delivered"].index(status) + 1]:
                record = good(api.post(f"/ops/orders/{record['id']}/tracking", headers=headers["ops"], json={
                    "carrier": "测试承运商", "tracking_number": "SHIP-TEST", "status": step, "note": "测试物流",
                }))
        return record

    return create


def ask(api, user, question, session):
    return good(api.post("/chat", headers=user, json={"session_id": session, "question": question}))


def confirm(api, user, preview, accepted=True):
    return good(api.post(f"/chat/confirmations/{preview['id']}", headers=user, json={"confirmed": accepted}))


def test_live_inventory_and_tracking_never_return_faq(client, headers, order):
    api, _ = client
    record = order(status="in_transit")
    user = headers["alice"]
    session = uuid4().hex
    tracking = ask(api, user, f"查订单 {record['id']} 的快递位置", session)
    assert tracking["intent"] == "tracking" and "SHIP-TEST" in tracking["answer"] and not tracking["references"]
    inventory = ask(api, user, "这单的库存还有多少？", session)
    assert inventory["intent"] == "catalog" and "可售" in inventory["answer"] and not inventory["references"]
    fresh = ask(api, user, "我的订单还有几件库存？", uuid4().hex)
    assert fresh["response_type"] == "clarification"
    denied = ask(api, headers["bob"], f"订单 {record['id']} 还有库存吗？", uuid4().hex)
    assert denied["response_type"] == "clarification" and "可售" not in denied["answer"]
    sku = record["items"][0]["sku"]
    assert "可售" in ask(api, user, f"SKU {sku} 还有货吗？", uuid4().hex)["answer"]


def test_order_change_chat_forms_confirmations_and_permissions(client, headers, order, monkeypatch):
    from commerce.client import CommerceUnavailable

    api, _ = client
    user = headers["alice"]
    record = order()
    session = uuid4().hex
    ask(api, user, f"查订单 {record['id']}", session)
    response = ask(api, user, "帮我改地址", session)
    assert response["order_action"] == {"order_id": record["id"], "action": "address"}
    address = {"recipient": "测试买家", "phone": "13800000000", "province": "四川", "city": "成都",
               "district": "武侯区", "detail": "测试街十号"}
    payload = {"session_id": session, "change": {"action": "address", "expected_version": record["version"], "address": address}}
    assert api.post(f"/support/orders/{record['id']}/preview", headers=headers["bob"], json=payload).status_code == 404
    preview = good(api.post(f"/support/orders/{record['id']}/preview", headers=user, json=payload))
    assert address["phone"] not in preview["summary"]
    backend = api.app.state.commerce
    original = backend.change_order

    def lost_response(*args, **kwargs):
        original(*args, **kwargs)
        raise CommerceUnavailable()

    monkeypatch.setattr(backend, "change_order", lost_response)
    result = confirm(api, user, preview)
    assert result["status"] == "completed" and "address" not in result["result"]
    assert confirm(api, user, preview)["result"]["version"] == record["version"] + 1
    history = good(api.get(f"/chat/history/{session}", headers=user))
    assert address["phone"] not in str(history) and address["detail"] not in str(history)
    current = next(r for r in good(api.get("/support/orders", headers=user)) if r["id"] == record["id"])
    assert current["address"] == address
    cancel = ask(api, user, "帮我取消这单", session)
    assert cancel["confirmation"]["kind"] == "order_change"
    result = confirm(api, user, cancel["confirmation"])
    assert result["result"]["fulfillment_stage"] == "held"
    products = good(api.get("/support/products", headers=user))
    assert any(p["sku"] == record["items"][0]["sku"] and p["stock_initialized"] for p in products)


def test_state_change_invalidates_order_preview(client, headers, order):
    api, _ = client
    record = order()
    session = uuid4().hex
    preview = ask(api, headers["alice"], f"取消订单 {record['id']}", session)["confirmation"]
    good(api.post(f"/ops/orders/{record['id']}/events", headers=headers["ops"],
                  json={"action": "pick", "expected_version": record["version"]}))
    result = confirm(api, headers["alice"], preview)
    assert result["status"] == "failed" and result["result"]["code"] == "ORDER_VERSION"


def test_order_policy_uses_verified_scope(client, headers, order, tmp_path, monkeypatch):
    import json

    from commerce.knowledge import Knowledge

    api, _ = client
    record = order()
    sku = record["items"][0]["sku"]
    policy = {"id": "shop-policy", "category": "退换货", "title": "专属退货规则", "keywords": ["退货规则"],
              "answer": "请先核验防伪封签。", "merchant": "shop-a", "channel": "直播", "sku": sku,
              "policy_version": "live-v2"}
    path = tmp_path / "policy.json"
    path.write_text(json.dumps([policy]), encoding="utf-8")
    monkeypatch.setattr("commerce.knowledge.configured", lambda: (path, None, None))
    monkeypatch.setitem(vars(api.app.state)["_state"], "knowledge", Knowledge())
    backend = api.app.state.commerce
    get_order = backend.order

    def scoped_order(actor, order_id):
        return get_order(actor, order_id).model_copy(update={"merchant": "shop-a", "channel": "直播"})

    monkeypatch.setattr(backend, "order", scoped_order)
    user = headers["alice"]
    assert ask(api, user, "shop-a 直播退货规则", uuid4().hex)["references"] == []
    session = uuid4().hex
    ask(api, user, f"查订单 {record['id']}", session)
    response = ask(api, user, "这单的退货规则是什么？", session)
    assert response["references"][0]["source_version"] == "live-v2"
    denied = ask(api, headers["bob"], f"{record['id']} 的退货规则是什么？", uuid4().hex)
    assert denied["response_type"] == "clarification" and denied["references"] == []


def test_citations_sse_and_conversation_history(client, headers, order):
    api, _ = client
    user = headers["alice"]
    mine = order(status="in_transit")
    other = order(owner="bob")
    session = uuid4().hex
    answer = ask(api, user, "订单号在哪里？", session)
    assert answer["references"][0]["source_id"] == "order-number"
    assert ask(api, user, "帮我查物流", session)["response_type"] == "clarification"
    answer = ask(api, user, mine["id"].lower(), session)
    assert answer["intent"] == "tracking" and "SHIP-TEST" in answer["answer"]
    with api.stream("POST", "/chat/stream", headers=user,
                    json={"session_id": session, "question": "那这单能退吗？"}) as response:
        content = "\n".join(response.iter_lines())
    assert "event: delta" in content and "event: done" in content and "可以提交售后申请" in content
    denied = ask(api, user, f"查订单 {other['id']}", session)
    assert denied["response_type"] == "clarification" and "没有找到" in denied["answer"]
    result = good(api.get(f"/chat/history/{session}", headers=user))
    assert result["messages"][1]["references"][0]["source_id"] == "order-number"
    assert len(result["messages"]) == 10
    assert good(api.get(f"/chat/history/{session}", headers=headers["bob"]))["messages"] == []
    assert api.get("/ops/orders", headers=user).status_code == 403
    mine_visible = good(api.get("/support/orders", headers=user))
    assert all(record["owner"] == "alice" for record in mine_visible)


def test_refund_is_confirmed_audited_and_recorded_once(client, headers, order):
    api, _ = client
    mine = order()
    user = headers["alice"]
    session = uuid4().hex
    preview = ask(api, user, f"我要给 {mine['id']} 申请仅退款，因为买错了", session)["confirmation"]
    assert preview and mine["id"] in preview["summary"]
    uri = f"/chat/confirmations/{preview['id']}"
    assert api.get(uri, headers=headers["bob"]).status_code == 404
    assert not [entry for entry in good(api.get("/support/cases", headers=user)) if entry["order_id"] == mine["id"]]
    with ThreadPoolExecutor(max_workers=4) as pool:
        confirmations = list(pool.map(lambda _: confirm(api, user, preview), range(4)))
    case_id = confirmations[0]["result"]["id"]
    assert {entry["result"]["id"] for entry in confirmations} == {case_id}
    assert confirmations[0]["result"]["status"] == "submitted"
    events = f"/ops/cases/{case_id}/events"
    assert api.post(events, headers=headers["ops"], json={"action": "complete", "reference": "too-early"}).status_code == 409
    assert good(api.post(events, headers=headers["ops"], json={"action": "approve"}))["status"] == "approved"
    assert api.post(events, headers=headers["ops"], json={"action": "complete"}).status_code == 422
    actual_ref = "RECEIPT-" + uuid4().hex
    done = good(api.post(events, headers=headers["ops"], json={"action": "complete", "reference": actual_ref}))
    assert done["status"] == "refunded" and done["reference"] == actual_ref
    reply = ask(api, user, f"{case_id} 处理到哪了", session)
    assert "已退款" in reply["answer"] and actual_ref not in reply["answer"]
    assert "没有找到" in ask(api, headers["bob"], case_id, session)["answer"]
    audits = good(api.get(f"/ops/audit/{case_id}", headers=headers["ops"]))
    assert [entry["new_status"] for entry in audits] == ["submitted", "approved", "refunded"]
    assert len([entry for entry in good(api.get("/support/cases", headers=user)) if entry["order_id"] == mine["id"]]) == 1


@pytest.mark.parametrize(("phrase", "status"), [("退货退款", "refunded"), ("换货", "exchanged")])
def test_return_exchange_product_slot_and_status(client, headers, order, phrase, status):
    api, _ = client
    mine = order(status="delivered", multi=True)
    user = headers["alice"]
    session = uuid4().hex
    reply = ask(api, user, f"我要为 {mine['id']} 申请{phrase}", session)
    assert reply["response_type"] == "clarification" and len(reply["clarification"]) == 2
    reply = ask(api, user, reply["clarification"][1], session)
    assert "补充" in reply["answer"]
    preview = ask(api, user, "尺码不合适", session)["confirmation"]
    assert preview and mine["items"][1]["sku"] in preview["summary"]
    case = confirm(api, user, preview)["result"]
    url = f"/ops/cases/{case['id']}/events"
    for action, expected in (("approve", "waiting_return"), ("receive_return", "processing"), ("complete", status)):
        event = {"action": action}
        if action == "complete":
            event["reference"] = "PROOF-" + uuid4().hex
        assert good(api.post(url, headers=headers["ops"], json=event))["status"] == expected


def test_lost_response_reconciles_and_cancelled_preview_never_writes(client, headers, order, monkeypatch):
    api, _ = client
    mine = order()
    user = headers["alice"]
    session = uuid4().hex
    question = f"申请 {mine['id']} 仅退款，因为买错了"
    cancelled = ask(api, user, question, session)["confirmation"]
    assert confirm(api, user, cancelled, False)["status"] == "cancelled"
    assert confirm(api, user, cancelled)["status"] == "cancelled"
    preview = ask(api, user, question, session)["confirmation"]
    service = api.app.state.commerce
    original = service.submit
    calls = []

    def lost(*args):
        case = original(*args)
        calls.append(case.id)
        raise CommerceUnavailable()

    with monkeypatch.context() as patch:
        patch.setattr(service, "submit", lost)
        patch.setattr(service, "operation", lambda *args: (_ for _ in ()).throw(CommerceUnavailable()))
        assert confirm(api, user, preview)["status"] == "processing"
    retry = confirm(api, user, preview)
    assert retry["status"] == "completed" and retry["result"]["id"] == calls[0]
    assert len(calls) == 1


def test_correction_topic_change_and_handoff(client, headers, order):
    api, _ = client
    first = order()
    second = order(status="shipped")
    user = headers["alice"]
    session = uuid4().hex
    old = ask(api, user, f"我要给 {first['id']} 仅退款，因为下错单", session)["confirmation"]
    answer = ask(api, user, f"改查 {second['id']} 的快递", session)
    assert second["id"] in answer["answer"] and "SHIP-TEST" in answer["answer"]
    assert confirm(api, user, old)["status"] == "cancelled"
    assert ask(api, user, "换个话题，优惠券为什么不生效？", session)["evidence_id"] == "promotion-coupon"
    assert ask(api, user, "那这单能退吗？", session)["response_type"] == "clarification"
    preview = ask(api, user, "转人工", session)["confirmation"]
    result = confirm(api, user, preview)["result"]
    ticket_id = result["ticket_id"]
    assert confirm(api, user, preview)["result"] == result
    assert all(row["id"] != ticket_id for row in good(api.get("/support/handoffs", headers=headers["bob"])))
    assert any(row["id"] == ticket_id for row in good(api.get("/ops/handoffs", headers=headers["ops"])))
    updated = good(api.put(f"/ops/handoffs/{ticket_id}", headers=headers["ops"], json={"status": "处理中"}))
    assert updated["status"] == "处理中"


def test_order_and_business_service_permission_boundaries(client, headers):
    api, upstream = client
    assert upstream.get("/internal/v1/orders", headers={"X-Support-Role": "admin"}).status_code == 401
    missing = {"owner": "not-registered", "items": [{"sku": "TEST-000", "quantity": 1}]}
    assert api.post("/ops/orders", headers=headers["ops"], json=missing).status_code == 422
    assert api.post("/ops/orders", headers=headers["alice"], json=missing).status_code == 403


def test_operational_order_retry_and_sensitive_message_guard(client, headers, order):
    api, _ = client
    record = order()
    payload = {"owner": "alice", "items": [{"sku": record["items"][0]["sku"], "quantity": 1}]}
    operator = headers["ops"] | {"Idempotency-Key": uuid4().hex}
    first = good(api.post("/ops/orders", headers=operator, json=payload), 201)
    repeat = good(api.post("/ops/orders", headers=operator, json=payload), 201)
    assert first["id"] == repeat["id"]
    payload["items"][0]["quantity"] = 2
    assert api.post("/ops/orders", headers=operator, json=payload).status_code == 409
    session = uuid4().hex
    message = ask(api, headers["alice"], "登录密码是 fake-test-credential", session)
    assert message["history_saved"] is False
    assert good(api.get(f"/chat/history/{session}", headers=headers["alice"]))["messages"] == []


def test_rejection_requires_reason_and_allows_new_application(client, headers, order):
    api, _ = client
    record = order()
    user = headers["alice"]
    session = uuid4().hex
    question = f"给 {record['id']} 退一下，因为买错了"
    initial = confirm(api, user, ask(api, user, question, session)["confirmation"])["result"]
    url = f"/ops/cases/{initial['id']}/events"
    assert api.post(url, headers=headers["ops"], json={"action": "reject"}).status_code == 422
    rejected = good(api.post(url, headers=headers["ops"], json={"action": "reject", "note": "请补充订单情况"}))
    assert rejected["status"] == "rejected"
    assert "请补充订单情况" in ask(api, user, initial["id"], session)["answer"]
    new = confirm(api, user, ask(api, user, question, session)["confirmation"])["result"]
    assert new["status"] == "submitted" and new["id"] != initial["id"]
