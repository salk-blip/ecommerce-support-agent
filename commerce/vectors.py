"""Publish a versioned FAQ snapshot to an independent Chroma service."""

import json
import os
import re
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit
from uuid import uuid4

from .catalog import DEFAULT_CORPUS, INDEX_SCHEMA, SCOPE_FIELDS, canonical, load, version_of


MODEL = "BAAI/bge-small-zh-v1.5"
VERSION = re.compile(r"[a-f0-9]{16}")
INDEX_DIR = DEFAULT_CORPUS.parent.parent / "data-vector" / "index"


def connect(url):
    import chromadb
    from chromadb.config import Settings

    address = urlsplit(url)
    if address.scheme not in {"http", "https"} or not address.hostname or address.path not in {"", "/"}:
        raise ValueError("Chroma 地址应为基础 HTTP(S) 地址")
    return chromadb.HttpClient(host=address.hostname, port=address.port or (443 if address.scheme == "https" else 80),
                               ssl=address.scheme == "https", settings=Settings(anonymized_telemetry=False))


def embedder(cache, *, offline):
    from fastembed import TextEmbedding

    return TextEmbedding(MODEL, cache_dir=str(cache), threads=2, cuda=False, local_files_only=offline)


def atomic_write(path, content):
    target = path.with_name(f".{path.name}-{uuid4().hex}.tmp")
    try:
        with target.open("xb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(target, path)
    finally:
        target.unlink(missing_ok=True)


def build(source, directory, chroma, model, *, batch_size=64):
    articles, duplicates = load(source)
    collection_name = build_collection(articles, chroma, model, batch_size=batch_size)
    current = directory / "current.json"
    if current.exists():
        old = Publication.read(current)
        atomic_write(directory / f"manifest-{old.version}.json", current.read_bytes())
    manifest, pointer = write_release(directory, articles, collection_name, duplicates)
    atomic_write(current, pointer.read_bytes())
    return manifest


def build_collection(articles, chroma, model, *, batch_size=64):
    version = version_of(articles)
    collection_name = f"commerce-{version}-{uuid4().hex[:8]}"
    collection = chroma.create_collection(collection_name, embedding_function=None,
                                           configuration={"hnsw": {"space": "cosine"}},
                                           metadata={"version": version, "model": MODEL, "schema": INDEX_SCHEMA})
    try:
        populate_collection(collection, articles, model, version, batch_size)
    except Exception:
        with suppress(Exception):
            chroma.delete_collection(collection_name)
        raise
    return collection_name


def populate_collection(collection, articles, model, version, batch_size):
    for offset in range(0, len(articles), batch_size):
        batch = articles[offset:offset + batch_size]
        passages = [article.passage for article in batch]
        collection.upsert(ids=[article.id for article in batch],
                          embeddings=[item.tolist() for item in model.embed(passages, batch_size=batch_size)],
                          documents=passages,
                          metadatas=[{"category": article.category, "source": article.source, "version": version,
                                      **{key: getattr(article, key) for key in SCOPE_FIELDS},
                                      "start_day": article.start_day, "end_day": article.end_day}
                                     for article in batch])
    if collection.count() != len(articles):
        raise RuntimeError("向量索引文档数与语料不符")
    sample = next(iter(model.query_embed([articles[0].title]))).tolist()
    if not collection.query(query_embeddings=[sample], n_results=1)["ids"][0]:
        raise RuntimeError("向量索引查询检查失败")


def write_release(directory, articles, collection_name=None, duplicates=0):
    version = version_of(articles)
    directory.mkdir(parents=True, exist_ok=True)
    corpus = directory / f"corpus-{version}.json"
    atomic_write(corpus, canonical(articles))
    manifest = {"version": version, "collection": collection_name, "model": MODEL,
                "mode": "hybrid" if collection_name else "lexical",
                "corpus": corpus.name, "articles": len(articles), "duplicates_removed": duplicates}
    pointer = directory / f"manifest-{version}.json"
    atomic_write(pointer, json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
    return manifest, pointer


def activate(directory, version, chroma):
    if not VERSION.fullmatch(version):
        raise ValueError("版本号格式无效")
    pointer = directory / f"manifest-{version}.json"
    publication = Publication.read(pointer)
    articles, _ = load(publication.corpus)
    if publication.version != version or version_of(articles) != version:
        raise ValueError("发布语料或向量集合校验失败，未切换版本")
    if publication.collection:
        validate_collection(chroma, publication, len(articles))
    atomic_write(directory / "current.json", pointer.read_bytes())
    return json.loads(pointer.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Publication:
    corpus: Path
    version: str
    collection: str | None
    articles: int | None = None

    @classmethod
    def read(cls, pointer):
        raw = json.loads(pointer.read_text(encoding="utf-8"))
        corpus = pointer.parent / raw["corpus"]
        collection = raw["collection"]
        count = raw.get("articles")
        mode = "hybrid" if collection else "lexical"
        if (raw["model"] != MODEL or not VERSION.fullmatch(raw["version"])
                or corpus.resolve().parent != pointer.parent.resolve()
                or raw["corpus"] != f"corpus-{raw['version']}.json"
                or (collection is not None and (not isinstance(collection, str) or not collection))
                or (count is not None and (type(count) is not int or count < 1))
                or raw.get("mode", mode) != mode):
            raise ValueError("向量清单与已配置的模型或发布目录不符")
        return cls(corpus, raw["version"], collection, count)


def validate_collection(chroma, publication, count=None):
    collection = chroma.get_collection(publication.collection, embedding_function=None)
    actual = collection.count()
    expected = count if count is not None else publication.articles
    if (collection.metadata.get("version") != publication.version or collection.metadata.get("model") != MODEL
            or collection.metadata.get("schema") != INDEX_SCHEMA or not actual
            or (expected is not None and actual != expected)):
        raise ValueError("Chroma 集合与发布版本不一致")
    return collection


class VectorSearch:
    def __init__(self, url, cache, publication):
        self.url = url
        self.cache = cache
        self.publication = publication
        self.lock = Lock()
        self.model = None
        self.collection = None

    def ready(self):
        with self.lock:
            if self.collection is None:
                collection = validate_collection(connect(self.url), self.publication)
                self.model = embedder(self.cache, offline=True)
                self.collection = collection
            return self.collection

    def search(self, question, *, scope, limit=20):
        collection = self.ready()
        vector = next(iter(self.model.query_embed([question]))).tolist()
        result = collection.query(query_embeddings=[vector], n_results=limit, include=["distances"],
                                  where=scope.chroma_filter())
        return [(item, 1.0 - distance) for item, distance in zip(result["ids"][0], result["distances"][0])]


def index_directory():
    explicit = os.getenv("COMMERCE_KNOWLEDGE_INDEX_DIR")
    legacy = os.getenv("COMMERCE_KNOWLEDGE_MANIFEST")
    return Path(explicit) if explicit else Path(legacy).parent if legacy else INDEX_DIR


def vector_for(publication):
    url = os.getenv("COMMERCE_CHROMA_URL")
    cache = os.getenv("COMMERCE_EMBED_CACHE", "data-vector/models")
    return VectorSearch(url, cache, publication) if url and publication.collection else None


def read_index(pointer, *, require_ready=False):
    publication = Publication.read(pointer)
    articles, _ = load(publication.corpus)
    if (version_of(articles) != publication.version
            or (publication.articles is not None and len(articles) != publication.articles)):
        raise ValueError("已发布语料的版本或数量校验失败")
    vector = vector_for(publication)
    if require_ready and publication.collection:
        if vector is None:
            raise ValueError("激活混合版本需要配置 Chroma")
        if vector.ready().count() != len(articles):
            raise ValueError("Chroma 集合文档数不符")
    return articles, vector


def configured():
    current = index_directory() / "current.json"
    pointer = current if current.is_file() else os.getenv("COMMERCE_KNOWLEDGE_MANIFEST")
    if not pointer:
        source = os.getenv("COMMERCE_KNOWLEDGE_SOURCE")
        return Path(source) if source else DEFAULT_CORPUS, None, None
    publication = Publication.read(Path(pointer))
    return publication.corpus, publication.version, vector_for(publication)
