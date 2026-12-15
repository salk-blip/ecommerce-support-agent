from concurrent.futures import ThreadPoolExecutor
import json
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


def test_case_attachment_ownership_limits_and_vision(client, headers, order, tmp_path, monkeypatch):
    from sqlalchemy import select
    from types import SimpleNamespace
    from database import SessionLocal, SupportAttachment
    from llm.base import Choice, Completion, Message

    api, _ = client
    alice, bob, ops = (headers[name] for name in ("alice", "bob", "ops"))
    monkeypatch.setenv("SUPPORT_UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("SUPPORT_UPLOAD_MAX_BYTES", "100")
    route = "/support/attachments"
    png = b"\x89PNG\r\n\x1a\nfixture"

    def upload(token, name="photo.png", content=png):
        return api.post(route, headers=token, files={"file": (name, content, "application/octet-stream")})

    assert upload(alice, "photo.jpg").status_code == 422
    assert upload(alice, content=b"invalid").status_code == 422
    assert upload(alice, content=png + b"x" * 100).status_code == 413
    first = good(upload(alice, "../../photo.png"), 201)["id"]
    second = good(upload(alice, "photo.jpg", b"\xff\xd8\xfffixture"), 201)["id"]
    third = good(upload(alice, "photo.webp", b"RIFF\x08\x00\x00\x00WEBPfixture"), 201)["id"]
    fourth = good(upload(alice), 201)["id"]
    other = good(upload(bob), 201)["id"]
    assert api.get(f"{route}/{first}").status_code == 401
    assert api.get(f"{route}/{first}", headers=bob).status_code == 404
    for token in (alice, ops):
        response = api.get(f"{route}/{first}", headers=token)
        assert response.content == png and response.headers["content-type"] == "image/png"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["content-security-policy"] == "default-src 'none'"

    record = order()
    card = ask(api, alice, f"我要给 {record['id']} 申请仅退款，因为买错了", uuid4().hex)["confirmation"]
    confirm_path = f"/chat/confirmations/{card['id']}"
    assert api.post(confirm_path, headers=alice, json={"confirmed": True, "attachment_ids": [other]}).status_code == 404
    initial = good(api.post(confirm_path, headers=alice, json={"confirmed": True, "attachment_ids": [first]}))["result"]
    case_id = initial["id"]
    assert initial["attachment_ids"] == [first]
    assert confirm(api, alice, card)["result"]["attachment_ids"] == [first]
    case_path = f"/support/cases/{case_id}/attachments"
    assert api.post(case_path, headers=bob, json={"attachment_ids": [other]}).status_code == 404
    added = good(api.post(case_path, headers=alice, json={"attachment_ids": [second, third]}))
    assert set(added["attachment_ids"]) == {first, second, third}
    assert good(api.post(case_path, headers=alice, json={"attachment_ids": [second]}))["attachment_ids"] == added["attachment_ids"]
    assert api.post(case_path, headers=alice, json={"attachment_ids": [fourth]}).status_code == 409
    with SessionLocal() as db:
        assert len(db.scalars(select(SupportAttachment).where(SupportAttachment.case_id == case_id)).all()) == 3
        assert db.get(SupportAttachment, first).storage_path.endswith(f"/{first}.png")
    review = f"/ops/cases/{case_id}/vision-review"
    assert api.post(review, headers=alice).status_code == 403
    monkeypatch.setenv("COMMERCE_VISION_REVIEW_ENABLED", "false")
    assert api.post(review, headers=ops).status_code == 501
    monkeypatch.setenv("COMMERCE_VISION_REVIEW_ENABLED", "true")
    monkeypatch.setenv("COMMERCE_VISION_MODEL", "isolated-vision-fixture")
    calls = []
    def vision(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("upstream unavailable")
        return Completion((Choice(Message('{"summary":"需人工核实","confidence":"low"}')),))
    monkeypatch.setattr(api.app.state.knowledge, "provider", SimpleNamespace(complete=vision))
    assert api.post(review, headers=ops).status_code == 503
    advice = good(api.post(review, headers=ops))
    assert advice["advisory_only"] is True and good(api.post(review, headers=ops)) == advice
    assert len(calls) == 2 and len(calls[1]["messages"][1]["content"]) == 4
    assert next(item for item in good(api.get("/support/cases", headers=alice)) if item["id"] == case_id)["status"] == initial["status"]


def test_session_pagination_ownership_and_delete(client, headers):
    api, _ = client
    alice, bob = headers["alice"], headers["bob"]
    session = uuid4().hex
    for _ in range(11):
        ask(api, alice, "订单号在哪里？", session)
    preview = ask(api, alice, "转人工", session)["confirmation"]
    route = f"/chat/sessions/{session}"
    history = f"/chat/history/{session}"
    assert good(api.get("/chat/sessions?limit=1", headers=alice))["items"][0]["session_id"] == session
    assert good(api.get(history, headers=bob))["messages"] == []
    assert api.patch(route, headers=bob, json={"title": "无权修改"}).status_code == 404
    assert api.delete(route, headers=bob).status_code == 404
    assert good(api.patch(route, headers=alice, json={"title": " 我的客服 "}))["title"] == "我的客服"
    newest = good(api.get(history, headers=alice))
    older = good(api.get(history, headers=alice, params={"before_id": newest["next_before_id"]}))
    ids = [message["id"] for message in older["messages"] + newest["messages"]]
    assert len(newest["messages"]) == 20 and newest["has_more"]
    assert len(ids) == 24 and ids == sorted(set(ids)) and not older["has_more"]
    assert api.delete(route, headers=alice).status_code == 204
    assert good(api.get(history, headers=alice))["messages"] == []
    assert good(api.get(f"/chat/confirmations/{preview['id']}", headers=alice))["status"] == "cancelled"


def test_legacy_session_can_be_listed_and_renamed(client, headers):
    from database import ChatMessage, SessionLocal

    api, _ = client
    session = uuid4().hex
    with SessionLocal() as db:
        db.add(ChatMessage(username="alice", session_id=session, role="user", content="旧会话首条消息"))
        db.commit()
    assert good(api.get("/chat/sessions?limit=1", headers=headers["alice"]))["items"][0]["title"] == "旧会话首条消息"
    assert good(api.patch(f"/chat/sessions/{session}", headers=headers["alice"],
                         json={"title": "新标题"}))["title"] == "新标题"


def test_feedback_permissions_trace_and_review(client, headers):
    api, _ = client
    alice, bob, ops = (headers[name] for name in ("alice", "bob", "ops"))
    session = uuid4().hex
    question = "订单号在哪里？"
    chat = api.post("/chat", headers=alice, json={"session_id": session, "question": question})
    answer = good(chat)
    history = f"/chat/history/{session}"
    asked, replied = good(api.get(history, headers=alice))["messages"]
    route = f"/chat/messages/{replied['id']}/feedback"
    payload = {"rating": "down", "reason_tag": "答非所问", "comment": "希望提供步骤"}
    assert replied["feedback"] is None
    assert api.put(f"/chat/messages/{asked['id']}/feedback", headers=alice, json=payload).status_code == 404
    assert api.put(route, headers=bob, json=payload).status_code == 404
    assert api.delete(route, headers=bob).status_code == 404
    assert api.put(route, headers=alice, json=payload | {"reason_tag": "无效原因"}).status_code == 422
    assert api.put(route, headers=alice, json=payload | {"comment": "长" * 301}).status_code == 422
    first = good(api.put(route, headers=alice, json=payload))
    assert good(api.put(route, headers=alice, json=payload)) == first
    assert good(api.get(history, headers=alice, params={"limit": 1}))["messages"][0]["feedback"] == payload
    assert api.get("/ops/feedback", headers=alice).status_code == 403
    assert api.get("/ops/feedback/export", headers=alice).status_code == 403
    listing = good(api.get("/ops/feedback", headers=ops, params={"reason_tag": "答非所问"}))
    item = next(row for row in listing["items"] if row["message_id"] == replied["id"])
    assert item["session_id"] == session and item["question"] == question and item["answer"] == answer["answer"]
    assert item["references"] == replied["references"] and item["intent"] == "knowledge"
    trace = item["trace_id"]
    assert trace == chat.headers["X-Request-ID"]
    assert "chat" in good(api.get(f"/ops/observability/traces/{trace}", headers=ops))["recent_stages"]
    review = f"/ops/feedback/{item['id']}"
    assert api.patch(review, headers=bob, json={"review_status": "resolved"}).status_code == 403
    resolved = good(api.patch(review, headers=ops, json={"review_status": "resolved", "reviewer_note": "补充步骤"}))
    assert resolved["review_status"] == "resolved" and resolved["reviewer_note"] == "补充步骤"
    assert good(api.put(route, headers=alice, json=payload)) == (first | {"updated_at": resolved["updated_at"]})
    assert any(row["id"] == item["id"] for row in good(api.get(
        "/ops/feedback?review_status=resolved", headers=ops))["items"])
    assert not any(row["id"] == item["id"] for row in good(api.get(
        "/ops/feedback?review_status=open", headers=ops))["items"])
    assert good(api.put(route, headers=alice, json=payload | {"rating": "up"}))["comment"] is None
    revised = next(row for row in good(api.get("/ops/feedback?rating=up", headers=ops))["items"]
                   if row["id"] == item["id"])
    assert revised["review_status"] == "open" and revised["reviewer_note"] is None and revised["reason_tag"] is None
    assert api.delete(route, headers=alice).status_code == 204
    assert api.delete(route, headers=alice).status_code == 204
    assert good(api.get(history, headers=alice))["messages"][-1]["feedback"] is None
    good(api.put(route, headers=alice, json=payload))
    assert api.patch(review, headers=ops, json={"review_status": "ignored"}).status_code == 404
    assert good(api.get(history, headers=alice))["messages"][-1]["feedback"] == payload


def test_feedback_export_scrubs_identifiers_and_delete_cleans_children(client, headers):
    from database import ChatMessageFeedback, ChatMessageMeta, SessionLocal
    from sqlalchemy import select

    api, _ = client
    alice, ops = headers["alice"], headers["ops"]
    session = uuid4().hex
    question = "专测导出：用户 ALICE 想查OD-TESTABCD的物流，电话 +86 138 0013 8000。"
    data = {"question": question, "session_id": session}
    with api.stream("POST", "/chat/stream", headers=alice, json=data) as stream:
        assert stream.status_code == 200
        assert "event: done" in stream.read().decode("utf-8")
        trace_id = stream.headers["X-Request-ID"]
    replied = good(api.get(f"/chat/history/{session}", headers=alice))["messages"][-1]
    message_id = replied["id"]
    route = f"/chat/messages/{message_id}/feedback"
    payload = {"rating": "down", "reason_tag": "查单不准", "comment": "只给运营看的说明"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(lambda _: good(api.put(route, headers=alice, json=payload)), range(4)))
    assert all(receipt == receipts[0] for receipt in receipts)
    reply = api.get("/ops/feedback/export", headers=ops)
    assert reply.headers["Cache-Control"] == "no-store" and "attachment" in reply.headers["Content-Disposition"]
    candidate = next(row for row in good(reply) if "专测导出" in row["question"])
    assert set(candidate) == {"question", "observed_intent", "reason_tag"}
    assert candidate["reason_tag"] == "查单不准" and candidate["question"].count("[已隐藏]") == 3
    assert all(value not in candidate["question"] for value in ("ALICE", "OD-TESTABCD", "138", "0013", "8000"))
    with SessionLocal() as db:
        metadata = db.get(ChatMessageMeta, message_id)
        assert metadata.trace_id == trace_id and metadata.response_type
        assert len(db.scalars(select(ChatMessageFeedback).where(ChatMessageFeedback.message_id == message_id)).all()) == 1
    assert api.delete(f"/chat/sessions/{session}", headers=alice).status_code == 204
    with SessionLocal() as db:
        assert db.get(ChatMessageMeta, message_id) is None
        assert db.scalar(select(ChatMessageFeedback).where(ChatMessageFeedback.message_id == message_id)) is None
    assert not any("专测导出" in row["question"] for row in good(api.get("/ops/feedback/export", headers=ops)))


def test_feedback_legacy_message_and_history_retention(client, headers, monkeypatch):
    from database import ChatMessage, ChatMessageFeedback, ChatMessageMeta, SessionLocal
    from sqlalchemy import select

    api, _ = client
    alice = headers["alice"]
    session = uuid4().hex
    monkeypatch.setenv("CHAT_MAX_MESSAGES_PER_SESSION", "20")
    with SessionLocal() as db:
        db.add(ChatMessage(username="alice", session_id=session, role="user", content="旧问题"))
        old = ChatMessage(username="alice", session_id=session, role="assistant", content="旧答复")
        db.add(old)
        db.flush()
        legacy_id = old.id
        db.commit()
    good(api.put(f"/chat/messages/{legacy_id}/feedback", headers=alice, json={"rating": "down"}))
    item = next(row for row in good(api.get("/ops/feedback", headers=headers["ops"]))["items"]
                if row["message_id"] == legacy_id)
    assert item["question"] == "旧问题" and item["trace_id"] is None and item["intent"] is None
    ask(api, alice, "订单号在哪里？", session)
    newer = good(api.get(f"/chat/history/{session}", headers=alice))["messages"][-1]["id"]
    good(api.put(f"/chat/messages/{newer}/feedback", headers=alice, json={"rating": "down"}))
    for _ in range(10):
        ask(api, alice, "订单号在哪里？", session)
    with SessionLocal() as db:
        assert db.get(ChatMessageMeta, newer) is None
        assert db.scalars(select(ChatMessageFeedback).where(ChatMessageFeedback.message_id.in_((legacy_id, newer)))).all() == []


def test_stream_synthesis_failure_publishes_and_saves_only_original_answer(client, headers, order, monkeypatch):
    api, _ = client
    user = headers["alice"]
    record = order(status="in_transit")
    question = f"查订单 {record['id']} 的快递位置"
    session = uuid4().hex
    prior = ask(api, user, question, uuid4().hex)["answer"]
    calls = []

    class Provider:
        def complete(self, **kwargs):
            raise ValueError("No intent override")

        def stream_text(self, *, on_delta, messages, **kwargs):
            calls.append(messages)
            on_delta("随后出现异常的临时文本")
            raise TimeoutError()

    monkeypatch.setenv("COMMERCE_SYNTHESIS_ENABLED", "true")
    monkeypatch.setattr(api.app.state.knowledge, "provider", Provider())
    with api.stream("POST", "/chat/stream", headers=user,
                    json={"question": question, "session_id": session}) as response:
        assert response.status_code == 200
        chunks = list(response.iter_lines())

    payloads = [json.loads(line.removeprefix("data: ")) for line in chunks if line.startswith("data: ")]
    assert len(calls) == 1 and "测试物流" not in str(calls)
    assert "".join(part["text"] for part in payloads[:-1]) == payloads[-1]["answer"] == prior
    assert good(api.get(f"/chat/history/{session}", headers=user))["messages"][-1]["content"] == prior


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


def test_buyer_login_api(client, headers):
    api, _ = client

    response = api.post("/auth/login", data={
        "username": "alice",
        "password": PASSWORD,
    })

    assert response.status_code == 200
    data = response.json()
    assert data["access_token"]
    assert data["user"]["username"] == "alice"