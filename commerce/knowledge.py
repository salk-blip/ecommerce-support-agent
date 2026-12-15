"""Filter commerce knowledge, retrieve with BM25 and BGE, and fuse ranked results."""

import json
import logging
import re
import os
import hashlib
from dataclasses import astuple, dataclass, replace
from collections import defaultdict
from types import MappingProxyType

from schemas import KnowledgeReference
from .catalog import DEFAULT_CORPUS, SearchScope, load, version_of
from .lexical import LexicalIndex, tokens
from .vectors import configured, read_index
from .retrieval_routing import business_read_intent, normalize_height, product_identifiers
from .interpretation import IDENTIFIERS
from .cache import TTLCache
from .reranking import CrossEncoder
from .telemetry import span
from .query_rewriting import rewrite


logger = logging.getLogger(__name__)
RECALL_LIMIT = 20
MIN_VECTOR_SIMILARITY = 0.55
RRF_K = 60
QUESTION_WORDS = re.compile(r"什么时间|什么时候|什么时候能|怎么|如何|怎样|什么|多久|怎么办|请问|能不能")
QUESTION_CUES = ("申请", "区别", "条件", "到账", "时效", "地址", "进度", "费用", "步骤", "流程")


@dataclass(frozen=True)
class KnowledgeSnapshot:
    articles: tuple
    by_id: object
    version: str
    lexical: LexicalIndex
    article_terms: object
    article_identifiers: object
    vector: object
    cache: TTLCache

    @property
    def mode(self):
        return "hybrid" if self.vector else "lexical"


class Knowledge:
    def __init__(self, provider=None, *, mode="configured"):
        expected = None
        self.vector_hits = 0
        self.vector_errors = 0
        try:
            path, expected, vector = configured() if mode != "bundled" else (DEFAULT_CORPUS, None, None)
            articles, _ = load(path)
            if expected and version_of(articles) != expected:
                raise ValueError("已发布语料的版本校验失败")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if mode == "hybrid":
                raise
            logger.warning("commerce_catalog_fallback error_type=%s", type(exc).__name__)
            articles, _ = load(DEFAULT_CORPUS)
            vector = None
        if mode == "lexical":
            vector = None
        if mode == "hybrid":
            if vector is None:
                raise RuntimeError("混合评测需要配置 Chroma 和已发布的索引清单。")
            vector.ready()
        self.provider = provider
        self.cache_size = int(os.getenv("COMMERCE_CACHE_SIZE", "0"))
        self.cache_ttl = float(os.getenv("COMMERCE_CACHE_TTL", "60"))
        self._snapshot = self.prepare_snapshot(articles, vector)
        directory = os.getenv("COMMERCE_RERANKER_PATH")
        self.reranker = CrossEncoder(directory) if directory else None

    def prepare_snapshot(self, articles, vector):
        articles = tuple(articles)
        return KnowledgeSnapshot(
            articles, MappingProxyType({article.id: article for article in articles}), version_of(articles),
            LexicalIndex(articles),
            MappingProxyType({article.id: frozenset(tokens(article.passage)) for article in articles}),
            MappingProxyType({article.id: product_identifiers(article.passage) for article in articles}),
            vector, TTLCache(self.cache_size, self.cache_ttl),
        )

    @property
    def snapshot(self):
        return self._snapshot

    articles = property(lambda self: self.snapshot.articles)
    by_id = property(lambda self: self.snapshot.by_id)
    version = property(lambda self: self.snapshot.version)

    @property
    def vector(self):
        return self.snapshot.vector

    @vector.setter
    def vector(self, value):
        self._snapshot = replace(self.snapshot, vector=value, cache=TTLCache(self.cache_size, self.cache_ttl))

    def reload(self, manifest_path, *, before_swap=None):
        articles, vector = read_index(manifest_path, require_ready=True)
        snapshot = self.prepare_snapshot(articles, vector)
        if before_swap is not None:
            before_swap()
        self._snapshot = snapshot
        return snapshot

    def match(self, question, *, model=True, scope=None, previous_id=None):
        if business_read_intent(question):
            return None
        snapshot = self.snapshot
        scope = scope if scope is not None else SearchScope()
        if previous_id:
            question = rewrite(question, previous_id, snapshot, scope)
            if business_read_intent(question):
                return None
        key = (snapshot.version, hashlib.sha256(question.encode()).hexdigest(), astuple(scope), model,
               bool(self.reranker))
        with span("retrieval", version=snapshot.version) as event:
            hit, result = snapshot.cache.get(key)
            event["cache_hit"] = hit
            if not hit:
                previous_errors = self.vector_errors
                result = self._match(question, model=model, scope=scope, snapshot=snapshot)
                # Avoid caching transient vector/model failures or unknown answers.
                if result is not None and (not model or self.provider is None) and previous_errors == self.vector_errors:
                    snapshot.cache.put(key, result)
            if result:
                event["article_id"] = result[0].id
            return result

    def _match(self, question, *, model=True, scope=None, snapshot):
        question = normalize_height(question)
        identifiers = product_identifiers(question)
        scope = scope if scope is not None else SearchScope()
        query = tuple(dict.fromkeys(tokens(question)))[:80]
        content_terms = set(tokens(QUESTION_WORDS.sub(" ", question)))
        terms = {}
        lexical = []
        for article_id in snapshot.lexical.search(query, scope, RECALL_LIMIT):
            article = snapshot.by_id[article_id]
            if not identifiers.issubset(snapshot.article_identifiers[article_id]):
                continue
            matched = [word for word in article.keywords if word.casefold() in question.casefold()]
            terms[article_id] = [word for word in matched if not any(word != other and word in other for other in matched)]
            overlap = len(snapshot.article_terms[article_id].intersection(content_terms))
            exact_identifier = len(query) == overlap == 1 and query[0].isascii()
            if terms[article_id] or overlap >= max(2, len(content_terms) / 4) or exact_identifier:
                lexical.append(article_id)
        lexical.sort(key=lambda item: max(map(len, terms[item]), default=0), reverse=True)
        semantic = []
        if snapshot.vector:
            try:
                semantic = [item for item, score in snapshot.vector.search(question, scope=scope, limit=RECALL_LIMIT)
                            if score >= MIN_VECTOR_SIMILARITY and item in snapshot.by_id and scope.allows(snapshot.by_id[item])]
                semantic = [item for item in semantic if identifiers.issubset(snapshot.article_identifiers[item])]
                self.vector_hits += 1
            except Exception as exc:
                self.vector_errors += 1
                logger.warning("commerce_vector_fallback error_type=%s", type(exc).__name__)
        scores = defaultdict(float)
        for route in (lexical, semantic):
            for rank, article_id in enumerate(dict.fromkeys(route), 1):
                scores[article_id] += 1 / (RRF_K + rank)
        semantic_ids = set(semantic)
        candidates = sorted(scores, key=lambda item: (-scores[item], not bool(terms.get(item)),
                                                       item not in semantic_ids, item))
        if not candidates:
            return None
        # A specific phrase such as 发票补发 takes precedence over a broad match such as 发票.
        decisive_keyword = False
        if lexical and candidates[0] != lexical[0]:
            exact = max(map(len, terms[lexical[0]]), default=0)
            broad = max(map(len, terms.get(candidates[0], [])), default=0)
            if exact >= 3 and exact - broad >= 2:
                candidates.remove(lexical[0])
                candidates.insert(0, lexical[0])
                decisive_keyword = True
        selected = snapshot.by_id[candidates[0]]
        ambiguous = not terms.get(selected.id) or bool(lexical and semantic and lexical[0] != semantic[0])
        independently_ranked = False
        if self.reranker and ambiguous and not decisive_keyword and len(candidates) > 1:
            try:
                with span("reranker", candidates=min(5, len(candidates))) as event:
                    ranked = self.reranker.rank(question, [snapshot.by_id[item] for item in candidates[:5]])
                    selected = ranked[0][0]
                    event["article_id"] = selected.id
                    independently_ranked = True
            except Exception as exc:
                logger.warning("commerce_cross_encoder_fallback error_type=%s", type(exc).__name__)
        if model and self.provider and not independently_ranked and ambiguous and not decisive_keyword and len(candidates) > 1:
            shortlist = candidates[:3]
            # Include scoped, published evidence and redact identifiers from user text.
            public_candidates = [{"id": item, "title": snapshot.by_id[item].title, "matched_terms": terms.get(item, []),
                                  "evidence": snapshot.by_id[item].answer[:400]}
                                 for item in shortlist]
            try:
                reply = self.provider.complete(operation="commerce_rerank", messages=[
                    {"role": "system", "content": (
                        "为电商客服选择最相关的一条知识。优先匹配具体问题，忽略无法佐证的候选。"
                        "根据问题和证据选择能回答具体问题的一条知识。品牌、型号和条件必须相符。"
                        "候选仅有泛泛关联、缺少回答依据时输出 NONE。"
                        "只输出候选的 id 或 NONE，不加标点或解释。"
                    )},
                    {"role": "user", "content": json.dumps({
                        "candidates": public_candidates,
                        "question": IDENTIFIERS.sub("[已隐藏]", question[:400]),
                        "question_cues": [cue for cue in QUESTION_CUES if cue in question],
                    }, ensure_ascii=False)},
                ], temperature=0, max_tokens=32).choices[0].message.content
                choice = (reply or "").strip()
                if choice == "NONE":
                    return None
                if choice in shortlist:
                    selected = snapshot.by_id[choice]
            except Exception as exc:
                logger.info("commerce_rerank_fallback error_type=%s", type(exc).__name__)
        reference = KnowledgeReference(title=selected.title, steps=selected.answer, source_id=selected.id,
                                       source_name=selected.source, source_version=selected.policy_version or snapshot.version,
                                       document_id=selected.document_id, source_location=selected.source_location)
        return selected, reference
