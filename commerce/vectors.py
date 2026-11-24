"""Publish a versioned FAQ snapshot to an independent Chroma service."""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit
from uuid import uuid4

from .catalog import DEFAULT_CORPUS, INDEX_SCHEMA, SCOPE_FIELDS, canonical, load, version_of


MODEL = "BAAI/bge-small-zh-v1.5"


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
    version = version_of(articles)
    collection_name = f"commerce-{version}-{uuid4().hex[:8]}"
    collection = chroma.create_collection(collection_name, embedding_function=None,
                                           configuration={"hnsw": {"space": "cosine"}},
                                           metadata={"version": version, "model": MODEL, "schema": INDEX_SCHEMA})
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

    directory.mkdir(parents=True, exist_ok=True)
    corpus = directory / f"corpus-{version}.json"
    atomic_write(corpus, canonical(articles))
    manifest = {"version": version, "collection": collection_name, "model": MODEL,
                "corpus": corpus.name, "articles": len(articles), "duplicates_removed": duplicates}
    atomic_write(directory / f"manifest-{version}.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
    current = directory / "current.json"
    if current.exists():
        old = json.loads(current.read_text(encoding="utf-8"))
        Publication.read(current)
        atomic_write(directory / f"manifest-{old['version']}.json", current.read_bytes())
    atomic_write(directory / "current.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
    return manifest


def activate(directory, version, chroma):
    import re
    if not re.fullmatch(r"[a-f0-9]{16}", version):
        raise ValueError("版本号格式无效")
    pointer = directory / f"manifest-{version}.json"
    publication = Publication.read(pointer)
    articles, _ = load(publication.corpus)
    collection = chroma.get_collection(publication.collection, embedding_function=None)
    if (publication.version != version or version_of(articles) != version
            or collection.count() != len(articles) or collection.metadata.get("version") != version
            or collection.metadata.get("model") != MODEL or collection.metadata.get("schema") != INDEX_SCHEMA):
        raise ValueError("发布语料或向量集合校验失败，未切换版本")
    atomic_write(directory / "current.json", pointer.read_bytes())
    return json.loads(pointer.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Publication:
    corpus: Path
    version: str
    collection: str

    @classmethod
    def read(cls, pointer):
        raw = json.loads(pointer.read_text(encoding="utf-8"))
        corpus = pointer.parent / raw["corpus"]
        if (raw["model"] != MODEL or corpus.parent.resolve() != pointer.parent.resolve()
                or raw["corpus"] != f"corpus-{raw['version']}.json"):
            raise ValueError("向量清单与已配置的模型或发布目录不符")
        return cls(corpus, raw["version"], raw["collection"])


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
                collection = connect(self.url).get_collection(self.publication.collection, embedding_function=None)
                if (collection.metadata.get("version") != self.publication.version
                        or collection.metadata.get("model") != MODEL
                        or collection.metadata.get("schema") != INDEX_SCHEMA or not collection.count()):
                    raise ValueError("Chroma 集合与发布版本不一致")
                self.model = embedder(self.cache, offline=True)
                self.collection = collection
            return self.collection

    def search(self, question, *, scope, limit=20):
        collection = self.ready()
        vector = next(iter(self.model.query_embed([question]))).tolist()
        result = collection.query(query_embeddings=[vector], n_results=limit, include=["distances"],
                                  where=scope.chroma_filter())
        return [(item, 1.0 - distance) for item, distance in zip(result["ids"][0], result["distances"][0])]


def configured():
    pointer = os.getenv("COMMERCE_KNOWLEDGE_MANIFEST")
    url = os.getenv("COMMERCE_CHROMA_URL")
    if not pointer:
        source = os.getenv("COMMERCE_KNOWLEDGE_SOURCE")
        return Path(source) if source else DEFAULT_CORPUS, None, None
    publication = Publication.read(Path(pointer))
    cache = os.getenv("COMMERCE_EMBED_CACHE", "data-vector/models")
    return publication.corpus, publication.version, VectorSearch(url, cache, publication) if url else None
