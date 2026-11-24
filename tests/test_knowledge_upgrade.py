import json
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

from commerce.catalog import DEFAULT_CORPUS, SearchScope, canonical, load
from commerce.dialogue import plan
from commerce.interpretation import interpret
from commerce.knowledge import Knowledge
from scripts.schedule_evaluation import due_week
from commerce.retrieval_routing import business_read_intent, normalize_height


@pytest.mark.parametrize("question,intent", [
    ("帮我查订单 OD-NOTFOUND 的实际快递位置", "tracking"),
    ("我的订单现在还剩几件库存？", "catalog"),
    ("SKU SHIRT-01 现在有货吗？", "catalog"),
    ("订单 OD-ABCD 的运单号是什么？", "tracking"),
    ("这单现在的库存是什么？", "catalog"),
    ("怎么查物流？", None),
    ("库存是什么意思？", None),
    ("订单 OD-ABCD 的退货政策是什么？", None),
])
def test_static_knowledge_does_not_answer_live_business_queries(question, intent):
    assert business_read_intent(question) == intent
    if intent:
        assert Knowledge(mode="bundled").match(question) is None


def test_model_identifier_filter_applies_to_both_recall_routes():
    class Vectors:
        def search(self, question, *, scope, limit):
            return [("ceqa-1737", 0.99), ("ceqa-1706", 0.78)]

    knowledge = Knowledge(mode="bundled")
    knowledge.vector = Vectors()
    assert knowledge.match("QV这个牌子有些什么洗护产品？", model=False)[0].id == "ceqa-1706"
    assert knowledge.match("UNKNOWNBRAND999 有什么洗护用品？", model=False) is None
    assert normalize_height("身高一米八和一米七五") == "身高180厘米和175厘米"


def test_optional_rerank_can_abstain_without_exposing_user_identifiers():
    class Provider:
        def complete(self, **kwargs):
            payload = json.loads(kwargs["messages"][-1]["content"])
            assert "13900001111" not in payload["question"]
            assert payload["question"] and all(row["evidence"] for row in payload["candidates"])
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="NONE"))])

    class Vectors:
        def search(self, question, *, scope, limit):
            return [("exchange-guide", 0.94), ("logistics-query", 0.91)]

    knowledge = Knowledge(Provider(), mode="bundled")
    knowledge.vector = Vectors()
    assert knowledge.match("如何查物流？请联系13900001111") is None


def test_catalog_normalizes_duplicate_records_and_rejects_bad_labels():
    records = json.loads(DEFAULT_CORPUS.read_text(encoding="utf-8"))
    with TemporaryDirectory(prefix="knowledge-test-") as directory:
        content = Path(directory) / "data.jsonl"
        example = records[0]
        with content.open("w", encoding="utf-8") as stream:
            for row in (example, example | {"title": " " + example["title"]}):
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        items, discarded = load(content)
        assert len(items) == discarded == 1
        assert canonical(items)
        content.write_text(json.dumps(example | {"category": "未知类别"}, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(ValueError, match="无法通过校验"):
            load(content)


def test_lexical_retrieval_remains_available_when_vectors_fail():
    class Offline:
        def search(self, question, *, scope, limit):
            raise ConnectionError

    knowledge = Knowledge(mode="bundled")
    knowledge.vector = Offline()
    assert knowledge.match("如何查物流？")[0].id == "logistics-query"
    assert knowledge.vector_errors == 1


def test_bm25_distinguishes_return_instructions_and_unrelated_questions():
    knowledge = Knowledge(mode="bundled")
    assert knowledge.match("退货退款怎么申请？")[0].id == "returns-guide"
    assert knowledge.match("银河客船什么时候起飞") is None


def test_fusion_preserves_specific_phrase_over_generic_vector_candidate():
    class Vectors:
        def search(self, question, *, scope, limit):
            return [("invoice-apply", 0.92), ("invoice-correct", 0.59)]

    knowledge = Knowledge(mode="bundled")
    knowledge.vector = Vectors()
    assert knowledge.match("怎么申请发票补发？", model=False)[0].id == "invoice-correct"


def test_policy_scope_is_applied_before_bm25_and_to_vector_candidates(tmp_path, monkeypatch):
    path = tmp_path / "policies.json"
    common = {"category": "退换货", "title": "直播耳机政策", "keywords": ["拆封核验"],
              "answer": "拆封后需要完成防伪封签检查。", "channel": "直播", "sku": "HEADSET-01"}
    path.write_text(json.dumps([
        common | {"id": "current", "merchant": "shop-a", "effective_from": "2026-11-01",
                  "effective_until": "2026-11-30", "policy_version": "v2"},
        common | {"id": "expired", "merchant": "shop-a", "effective_until": "2026-10-31"},
        common | {"id": "other", "merchant": "shop-b"},
    ]), encoding="utf-8")
    monkeypatch.setattr("commerce.knowledge.configured", lambda: (path, None, None))
    knowledge = Knowledge()
    scope = SearchScope("shop-a", "直播", "HEADSET-01", date(2026, 11, 1))
    assert knowledge.match("怎么做防伪封签检查", scope=scope)[0].id == "current"
    assert knowledge.match("怎么做防伪封签检查") is None
    assert knowledge.match("怎么做防伪封签检查", scope=SearchScope("shop-a", "店铺", "HEADSET-01", scope.on)) is None

    class Vectors:
        def search(self, question, *, scope, limit):
            assert {"merchant": {"$in": ["", "shop-a"]}} in scope.chroma_filter()["$and"]
            return [("other", 0.99), ("expired", 0.98), ("current", 0.88)]

    knowledge.vector = Vectors()
    article, reference = knowledge.match("这个有规定吗", scope=scope)
    assert article.id == "current" and reference.source_version == "v2"


def test_rerank_is_optional_and_limited_to_retrieved_articles():
    class Provider:
        def complete(self, **kwargs):
            self.calls += 1
            assert kwargs["operation"] == "commerce_rerank"
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="not-a-candidate"))])

    class Vectors:
        def search(self, question, *, scope, limit):
            return [("exchange-guide", 0.94), ("logistics-query", 0.91)]

    provider = Provider()
    provider.calls = 0
    knowledge = Knowledge(provider, mode="bundled")
    assert knowledge.match("如何查物流？")[0].id == "logistics-query"
    assert provider.calls == 0
    knowledge.vector = Vectors()
    assert knowledge.match("如何查物流？", model=False)[0].id == "logistics-query"
    assert provider.calls == 0
    assert knowledge.match("如何查物流？")[0].id == "logistics-query"
    assert provider.calls == 1


def test_structured_model_suggestions_only_enable_reads():
    class Provider:
        def __init__(self, content):
            self.content = content

        def complete(self, **kwargs):
            assert "13900001111" not in str(kwargs["messages"])
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.content))])

    assert interpret(Provider('{"intent":"apply"}'), "联系 13900001111", None) is None
    hint = interpret(Provider('{"intent":"tracking"}'), "刚才那件到了没", None)
    assert plan("刚才那件到了没", None, hint)[0].intent == "tracking"


def test_weekly_slot_uses_shanghai_time():
    assert due_week(datetime(2026, 11, 22, 18, 59, tzinfo=timezone.utc)) == "2026-11-16"
    assert due_week(datetime(2026, 11, 22, 19, 0, tzinfo=timezone.utc)) == "2026-11-23"
