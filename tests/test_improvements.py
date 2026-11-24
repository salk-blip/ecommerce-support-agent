import json
from pathlib import Path
from types import SimpleNamespace
from dataclasses import asdict

import pytest

from commerce.cache import TTLCache
from commerce.catalog import Article, SearchScope, canonical, load, version_of
from commerce.documents import chunk_document
from commerce.knowledge import Knowledge
from commerce.planning import plan
from commerce.interpretation import Reading
from commerce.query_rewriting import rewrite
from commerce.telemetry import snapshot, span, trace_session
from commerce.vectors import activate, MODEL


def test_cache_isolation_and_eviction():
    cache = TTLCache(1, 60)
    cache.put("a", {"value": []})
    result = cache.get("a")[1]
    result["value"].append("modified")
    assert cache.get("a")[1] == {"value": []}
    cache.put("b", 2)
    assert cache.get("a") == (False, None)


def test_cache_expiration(monkeypatch):
    import commerce.cache as module
    monkeypatch.setattr(module, "monotonic", lambda: 0)
    cache = TTLCache(2, 1)
    cache.put("a", 1)
    monkeypatch.setattr(module, "monotonic", lambda: 2)
    assert not cache.get("a")[0]


def test_chunks_roundtrip_and_location(tmp_path):
    path = tmp_path / "售后.md"
    body = "商品须保持完好。属于例外情形的，请先联系人工核实。\n" * 35
    path.write_text("# 售后\n## 退货条件\n" + body + "## 保修\n请提供购买凭证。", encoding="utf-8")
    records = chunk_document(path, category="退换货", merchant="test", max_chars=240, overlap=60)
    assert len(records) > 3
    assert all(len(row["answer"]) <= 240 and row["source_location"].startswith("L") for row in records)
    assert all(row["merchant"] == "test" and row["document_id"] for row in records)
    assert records[-1]["title"] == "售后 / 保修"
    assert len({row["id"] for row in records}) == len(records)
    output = tmp_path / "chunks.jsonl"
    output.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in records), encoding="utf-8")
    assert load(output)[0]


def test_legacy_corpus_hash_unchanged():
    article = Article("test", "商品", "商品说明", [], "说明")
    legacy = asdict(article)
    legacy.pop("document_id")
    legacy.pop("source_location")
    assert canonical([article]) == json.dumps([legacy], ensure_ascii=False, sort_keys=True).encode()


def test_rewrite_uses_published_scoped_title():
    article = Article("return", "退换货", "退货运费承担", [], "规则", merchant="jd")
    knowledge = SimpleNamespace(by_id={"return": article}, version="test")
    assert rewrite("那要钱吗", "return", knowledge) == "那要钱吗"
    assert rewrite("那要钱吗", "return", knowledge, SearchScope(merchant="jd")) == "退货运费承担 那要钱吗"
    assert rewrite("另外，什么时候发货", "return", knowledge, SearchScope(merchant="jd")) == "另外，什么时候发货"


def test_model_hint_cannot_invent_write_evidence():
    turn, _ = plan("有点问题", None, Reading(intent="cancel_order", confidence=.99, evidence="取消订单"))
    assert turn.intent == "clarify_intent"
    turn, _ = plan("东西别发了", None, Reading(intent="cancel_order", confidence=.99, evidence="别发了"))
    assert turn.intent == "cancel_order"


def test_classifier_corrects_a_matching_rule():
    question = "这单还没出库，麻烦把送货地点换一下"
    turn, _ = plan(question, None, Reading(intent="change_address", confidence=.98, evidence="送货地点换一下"))
    assert turn.intent == "change_address"
    question = "一边查一下送到哪里了，一边替我办退货"
    assert plan(question, None, Reading(intent="tracking", multiple=True))[0].intent == "clarify_intent"


def test_conversation_rewrite_uses_stored_reference(client):
    api, _ = client
    password = "rewrite-test-password"
    api.post("/auth/register", json={"username": "rewriteuser", "password": password})
    token = api.post("/auth/login", data={"username": "rewriteuser", "password": password}).json()["access_token"]
    headers = {"Authorization": "Bearer " + token}
    for question in ("优惠券有哪些使用条件", "那能一起用吗"):
        response = api.post("/chat", headers=headers, json={"session_id": "rewrite-test", "question": question})
        assert response.status_code == 200, response.text
        assert response.json()["references"][0]["source_id"] == "promotion-coupon"


def test_low_confidence_and_multi_request_clarifies():
    for hint in (Reading(intent="knowledge", confidence=.4), Reading(intent="knowledge", multiple=True)):
        assert plan("看看这个", None, hint)[0].intent == "clarify_intent"


def test_structured_entities_survive_classifier():
    turn, conflict = plan("查询订单 OD-12345 SKU SHIRT-01", None)
    assert conflict is None and turn.value("order") == "OD-12345" and turn.value("sku") == "SHIRT-01"


def test_trace_tree_and_content_filter():
    with trace_session("test-improvements"):
        with span("parent", question="private", model="test"):
            with span("child", total_tokens=20):
                pass
    events = snapshot("test-improvements")["events"]
    child, parent = events[-2:]
    assert child["parent_id"] == parent["span_id"] and parent["parent_id"] is None
    assert "private" not in json.dumps(events)


def test_reranker_failure_preserves_retrieval(monkeypatch):
    monkeypatch.delenv("COMMERCE_KNOWLEDGE_MANIFEST", raising=False)
    index = Knowledge(mode="bundled")
    baseline = index.match("发票如何补开", model=False)
    class Broken:
        def rank(self, *args):
            raise RuntimeError("offline")
    index.reranker = Broken()
    assert index.match("发票如何补开", model=False) == baseline


def test_rollback_checks_collection_before_switching(tmp_path):
    article = Article("test", "商品", "商品说明", [], "说明")
    version = version_of([article])
    (tmp_path / f"corpus-{version}.json").write_bytes(canonical([article]))
    manifest = dict(version=version, model=MODEL, collection="test", corpus=f"corpus-{version}.json")
    (tmp_path / f"manifest-{version}.json").write_text(json.dumps(manifest), encoding="utf-8")
    pointer = tmp_path / "current.json"
    pointer.write_text("original", encoding="utf-8")
    collection = SimpleNamespace(count=lambda: 2, metadata={"version": version, "model": MODEL, "schema": 2})
    chroma = SimpleNamespace(get_collection=lambda *args, **kwargs: collection)
    with pytest.raises(ValueError):
        activate(tmp_path, version, chroma)
    assert pointer.read_text() == "original"
    collection.count = lambda: 1
    assert activate(tmp_path, version, chroma)["version"] == version


def test_admin_observability_permissions(client):
    import auth
    api, _ = client
    password = "trace-test-password"
    auth.create_admin_user("traceops", password)
    api.post("/auth/register", json={"username": "traceuser", "password": password})
    headers = {}
    for key, username in (("ops", "traceops"), ("alice", "traceuser")):
        token = api.post("/auth/login", data={"username": username, "password": password}).json()["access_token"]
        headers[key] = {"Authorization": "Bearer " + token}
    for path in ("/ops/observability", "/ops/queue-metrics"):
        assert api.get(path).status_code == 401
        assert api.get(path, headers=headers["alice"]).status_code == 403
        assert api.get(path, headers=headers["ops"]).status_code == 200
