from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import auth
from commerce import knowledge_admin, vectors
from commerce.gateway import create_app
from commerce.knowledge import Knowledge
from test_commerce import good


@pytest.fixture
def kb(tmp_path, monkeypatch):
    monkeypatch.setenv("COMMERCE_KNOWLEDGE_INDEX_DIR", str(tmp_path))
    monkeypatch.delenv("COMMERCE_KNOWLEDGE_MANIFEST", raising=False)
    monkeypatch.delenv("COMMERCE_CHROMA_URL", raising=False)
    knowledge = Knowledge(mode="bundled")
    with TestClient(create_app(commerce_client=SimpleNamespace(), knowledge=knowledge)) as api:
        suffix = uuid4().hex[:12]
        admin, buyer = f"kb-admin-{suffix}", f"kb-buyer-{suffix}"
        auth.create_admin_user(admin, "kb-admin-test-password")
        auth.register_user(buyer, "kb-buyer-test-password")
        tokens = [{"Authorization": f"Bearer {auth.create_access_token(user, role)}"}
                  for user, role in ((admin, "admin"), (buyer, "user"))]
        yield api, *tokens, knowledge


def article(identifier, *, text="雾蓝礼盒专享说明：可以在订单里提交寄回申请。", merchant="", document_id=""):
    return {"id": identifier, "category": "退换货", "title": "雾蓝礼盒专享说明", "keywords": ["雾蓝礼盒", "专享说明"],
            "answer": text, "merchant": merchant, "document_id": document_id, "source_location": "L2-L2"}


def test_preview_validates_permissions_utf8_credentials_and_size(kb, tmp_path):
    api, admin, buyer, _ = kb
    route = "/ops/knowledge/preview-chunks"
    payload = {"filename": "policy.md", "category": "退换货", "content": "# 雾蓝礼盒\n从订单菜单申请寄回。"}
    assert api.post(route, headers=buyer, json=payload).status_code == 403
    result = good(api.post(route, headers=admin, json=payload))
    assert result["count"] == 1 and result["chunks"][0]["source_location"] == "L2-L2"
    upload = good(api.post(route, headers=admin, data={"category": "退换货"},
                           files={"file": ("policy.md", payload["content"].encode("utf-8"), "text/markdown")}))
    assert upload == result
    for changes in ({"content": "API_KEY=sk-example-fake-value"}, {"filename": "../secret.md"},
                    {"filename": "test.pdf"}, {"max_chars": 120, "overlap": 70}):
        assert api.post(route, headers=admin, json=payload | changes).status_code == 422
    assert api.post(route, headers=admin, data={"category": "退换货"},
                    files={"file": ("policy.txt", b"\xff", "text/plain")}).status_code == 422
    assert api.post(route, headers=admin, json=payload | {"content": "X" * (1024 * 1024 + 1)}).status_code == 413
    assert list(tmp_path.iterdir()) == []


def test_merge_hot_publish_rollback_restart_and_audit(kb, tmp_path, monkeypatch):
    api, admin, buyer, knowledge = kb
    path = "/ops/knowledge"
    before = knowledge.snapshot
    query = "雾蓝礼盒专享说明"
    assert api.get(f"{path}/articles", headers=buyer).status_code == 403
    assert api.post(f"{path}/publish", headers=buyer, json={"articles": [article("no")]}).status_code == 403
    assert knowledge.match(query, model=False) is None
    entered, proceed = Event(), Event()
    original = knowledge._match

    def paused(*args, **kwargs):
        entered.set()
        assert proceed.wait(timeout=8)
        return original(*args, **kwargs)

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
        patch.setattr(knowledge, "_match", paused)
        old_request = pool.submit(knowledge.match, query, model=False)
        try:
            assert entered.wait(timeout=8)
            published = good(api.post(f"{path}/publish", headers=admin, json={"articles": [article("blue-test")]}))
        finally:
            proceed.set()
        assert old_request.result(timeout=8) is None
    version = published["version"]
    assert published["mode"] == "lexical" and published["articles"] == len(before.articles) + 1
    assert knowledge.snapshot is not before and "blue-test" not in before.by_id and before.cache is not knowledge.snapshot.cache
    assert good(api.get(f"{path}/articles", headers=admin, params={"q": query, "page_size": 1}))["items"][0]["id"] == "blue-test"
    reply = good(api.post("/chat", headers=buyer, json={"session_id": uuid4().hex, "question": query}))
    assert "寄回申请" in reply["answer"] and reply["references"][0]["source_location"] == "L2-L2"
    assert Knowledge().version == version
    assert {entry["version"] for entry in good(api.get(f"{path}/versions", headers=admin))["items"]} == {before.version, version}
    rolled_back = good(api.post(f"{path}/versions/{before.version}/activate", headers=admin))
    assert rolled_back["version"] == before.version and knowledge.match(query, model=False) is None
    assert Knowledge().version == before.version and (tmp_path / "current.json").is_file()
    import ticket
    from errors import sqlite_connection
    with sqlite_connection(ticket.DB_PATH) as db:
        actions = db.execute("SELECT action, operator FROM audit_logs WHERE ticket_id=0 AND new_value IN (?, ?)",
                             (version, before.version)).fetchall()
    assert {action for action, operator in actions if operator.startswith("kb-admin-")} >= {
        "knowledge_publish", "knowledge_activate",
    }


def test_merge_replaces_one_document_scope_and_publish_lock(kb, tmp_path, monkeypatch):
    api, admin, _, knowledge = kb
    route = "/ops/knowledge/publish"
    doc = "sibling-document"
    fixtures = [article("old-jd", merchant="jd", document_id=doc),
                article("old-tmall", merchant="tmall", document_id=doc)]
    good(api.post(route, headers=admin, json={"articles": fixtures, "mode": "replace"}))
    baseline = knowledge.snapshot
    original = knowledge.prepare_snapshot
    entered, proceed = Event(), Event()

    def blocked(*args):
        entered.set()
        assert proceed.wait(timeout=8)
        return original(*args)

    monkeypatch.setattr(knowledge, "prepare_snapshot", blocked)
    data = {"articles": [article("new-jd", merchant="jd", document_id=doc, text="修订后的专享说明。")]}
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(api.post, route, headers=admin, json=data)
        try:
            assert entered.wait(timeout=8)
            assert knowledge.snapshot is baseline
            conflict = api.post(route, headers=admin, json=data)
            assert conflict.status_code == 409 and "KNOWLEDGE_PUBLISH_BUSY" in conflict.text
        finally:
            proceed.set()
        good(pending.result(timeout=8))
    assert set(knowledge.by_id) == {"old-tmall", "new-jd"}
    pointer = (tmp_path / "current.json").read_bytes()
    denied = api.post(route, headers=admin, json={"articles": [article("secret", text="API_KEY=sk-unsafe-test")]})
    assert denied.status_code == 422 and (tmp_path / "current.json").read_bytes() == pointer


def test_hybrid_publish_and_checked_rollback(kb, tmp_path, monkeypatch):
    api, admin, _, knowledge = kb
    collections = {}

    def create_collection(name, *, metadata, **kwargs):
        ids = []
        collection = SimpleNamespace(metadata=metadata, ids=ids, count=lambda: len(ids),
                                     upsert=lambda **fields: ids.extend(fields["ids"]),
                                     query=lambda **fields: {"ids": [ids[:1]], "distances": [[0.1]]})
        collections[name] = collection
        return collection

    chroma = SimpleNamespace(create_collection=create_collection,
                             get_collection=lambda name, **kwargs: collections[name],
                             delete_collection=lambda name: collections.pop(name))
    vector = SimpleNamespace(tolist=lambda: [1.0, 0.0])
    model = SimpleNamespace(embed=lambda passages, **kwargs: (vector for _ in passages),
                            query_embed=lambda passages: (vector for _ in passages))
    monkeypatch.setenv("COMMERCE_CHROMA_URL", "http://chroma.test:8000")
    monkeypatch.setattr(vectors, "connect", lambda url: chroma)
    monkeypatch.setattr(vectors, "embedder", lambda cache, *, offline: model)
    path = "/ops/knowledge"
    first = good(api.post(f"{path}/publish", headers=admin, json={"articles": [article("old-blue")], "mode": "replace"}))
    assert first["mode"] == "hybrid" and knowledge.match("雾蓝礼盒专享说明", model=False)
    version = first["version"]
    first_collection = next(iter(collections.values()))
    good(api.post(f"{path}/publish", headers=admin, json={"articles": [article("new-blue", text="新版说明")], "mode": "replace"}))
    active = (tmp_path / "current.json").read_bytes()
    first_collection.ids.append("incorrect-count")
    rollback = f"{path}/versions/{version}/activate"
    assert api.post(rollback, headers=admin).status_code == 409
    assert (tmp_path / "current.json").read_bytes() == active and "new-blue" in knowledge.by_id
    first_collection.ids.pop()
    assert good(api.post(rollback, headers=admin))["version"] == version
    assert set(knowledge.by_id) == {"old-blue"}


def test_failed_audit_rolls_back_pointer_and_does_not_expose_candidate(kb, tmp_path, monkeypatch):
    api, admin, _, knowledge = kb
    route = "/ops/knowledge/publish"
    existing = good(api.post(route, headers=admin, json={"articles": [article("first")]}))
    old = knowledge.snapshot
    current = (tmp_path / "current.json").read_bytes()

    def unavailable(*args):
        raise OSError("audit store unavailable")

    monkeypatch.setattr(knowledge_admin.ticket, "create_audit_log", unavailable)
    failed = api.post(route, headers=admin, json={"articles": [article("failed", text="独立失败候选说明")]})
    assert failed.status_code == 503
    assert knowledge.snapshot is old and (tmp_path / "current.json").read_bytes() == current
    versions = good(api.get("/ops/knowledge/versions", headers=admin))
    assert versions["current_version"] == existing["version"] and len(versions["items"]) == 2
