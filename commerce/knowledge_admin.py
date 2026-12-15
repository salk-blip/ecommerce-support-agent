"""Validate, publish and roll back the operator-managed knowledge corpus."""

import json
import os
from contextlib import contextmanager, suppress
from dataclasses import asdict
from pathlib import Path
from threading import Lock
from typing import Literal
from unicodedata import normalize

from fastapi import Request
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

import ticket
from errors import ServiceError
from slot_extractor import contains_secret
from . import vectors
from .catalog import CATEGORIES, clean, load, parse_records, version_of
from .documents import chunk_text
from .models import Payload


UPLOAD_LIMIT = 1024 * 1024
_publish_lock = Lock()


class ArticleDraft(Payload):
    id: str
    category: str
    title: str
    keywords: list[str]
    answer: str
    source: str = "电商帮助中心"
    merchant: str = ""
    channel: str = ""
    sku: str = ""
    effective_from: str = ""
    effective_until: str = ""
    policy_version: str = ""
    document_id: str = ""
    source_location: str = ""


class PublishRequest(Payload):
    articles: list[ArticleDraft] = Field(min_length=1)
    mode: Literal["merge", "replace"] = "merge"


class PreviewRequest(Payload):
    filename: str
    content: str
    category: str
    merchant: str = ""
    channel: str = ""
    policy_version: str = ""
    max_chars: int = Field(600, ge=120, le=2000)
    overlap: int = Field(80, ge=0, le=999)


def articles(knowledge, q, category, merchant, page, page_size):
    snapshot = knowledge.snapshot
    q = q.strip().casefold()
    matches = [article for article in snapshot.articles if
               (not category or article.category == category)
               and (merchant is None or article.merchant == merchant)
               and (not q or q in article.passage.casefold())]
    offset = (page - 1) * page_size
    return {"version": snapshot.version, "mode": snapshot.mode, "total": len(matches),
            "items": [asdict(article) for article in matches[offset:offset + page_size]],
            "categories": sorted(CATEGORIES)}


def preview_document(data):
    filename = clean(data.filename, 160)
    if any(char in filename for char in ("/", "\\", ":", "\x00")) or Path(filename).suffix.lower() not in {".md", ".txt"}:
        raise ValueError("仅支持 Markdown 和 TXT 文件名")
    content = data.content.removeprefix("\ufeff")
    if len(content.encode("utf-8")) > UPLOAD_LIMIT:
        raise ServiceError("KNOWLEDGE_UPLOAD_TOO_LARGE", "文档不能超过 1 MB。", 413)
    if "\x00" in content or contains_secret(normalize("NFKC", content)):
        raise ValueError("文档包含凭据或非法字符")
    options = data.model_dump(exclude={"filename", "content"})
    chunks = chunk_text(filename, content, **options)
    parsed, duplicates = parse_records(chunks)
    warnings = [f"已去除 {duplicates} 条重复切块。"] if duplicates else []
    return {"chunks": [asdict(article) for article in parsed], "count": len(parsed), "warnings": warnings}


async def preview(request):
    media_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if media_type not in {"application/json", "multipart/form-data"}:
        raise ServiceError("KNOWLEDGE_MEDIA_TYPE", "请提交 JSON 或 Markdown/TXT 表单。", 415)
    total = 0
    limit = 6 * UPLOAD_LIMIT if media_type == "application/json" else UPLOAD_LIMIT + 8192

    async def receive():
        nonlocal total
        message = await request.receive()
        total += len(message.get("body", b""))
        if total > limit:
            raise ServiceError("KNOWLEDGE_UPLOAD_TOO_LARGE", "文档不能超过 1 MB。", 413)
        return message

    bounded = Request(request.scope, receive)
    try:
        if media_type == "application/json":
            payload = await bounded.json()
        else:
            async with bounded.form(max_files=1, max_fields=9, max_part_size=UPLOAD_LIMIT) as form:
                payload = dict(form)
                upload = payload.pop("file", payload.get("content"))
                if isinstance(upload, UploadFile):
                    raw = await upload.read(UPLOAD_LIMIT + 1)
                    if len(raw) > UPLOAD_LIMIT:
                        raise ServiceError("KNOWLEDGE_UPLOAD_TOO_LARGE", "文档不能超过 1 MB。", 413)
                    payload.update(filename=upload.filename, content=raw.decode("utf-8-sig"))
        data = PreviewRequest.model_validate(payload)
        return await run_in_threadpool(preview_document, data)
    except ValidationError as exc:
        raise ServiceError("INVALID_KNOWLEDGE_DOCUMENT", "请检查文档名称、分类和切块参数。", 422) from exc
    except UnicodeError as exc:
        raise ServiceError("INVALID_KNOWLEDGE_DOCUMENT", "文档必须使用 UTF-8 编码。", 422) from exc
    except ValueError as exc:
        message = str(exc) if not isinstance(exc, json.JSONDecodeError) else "无效的 JSON 文档。"
        raise ServiceError("INVALID_KNOWLEDGE_DOCUMENT", message, 422) from exc


@contextmanager
def exclusive_release():
    if not _publish_lock.acquire(blocking=False):
        raise ServiceError("KNOWLEDGE_PUBLISH_BUSY", "有其他知识版本正在发布或切换。", 409)
    try:
        yield
    finally:
        _publish_lock.release()


def merge_articles(current, incoming):
    def document_key(article):
        return article.document_id, article.merchant, article.channel, article.sku

    documents = {document_key(article) for article in incoming if article.document_id}
    ids = {article.id for article in incoming}
    return [article for article in current
            if article.id not in ids and document_key(article) not in documents] + list(incoming)


def _activate(knowledge, pointer, directory, actor, action, old_version):
    current = directory / "current.json"
    previous = current.read_bytes() if current.exists() else None

    def advance():
        vectors.atomic_write(current, pointer.read_bytes())
        try:
            ticket.create_audit_log(0, action, old_version, vectors.Publication.read(pointer).version, actor)
        except Exception:
            if previous is None:
                current.unlink(missing_ok=True)
            else:
                vectors.atomic_write(current, previous)
            raise

    return knowledge.reload(pointer, before_swap=advance)


def release_result(snapshot, duplicates=0):
    return {"version": snapshot.version, "articles": len(snapshot.articles),
            "duplicates_removed": duplicates, "mode": snapshot.mode, "reloaded": True}


def publish(knowledge, data, actor):
    with exclusive_release():
        current = knowledge.snapshot
        directory = vectors.index_directory()
        try:
            incoming, duplicates = parse_records([article.model_dump() for article in data.articles])
            merged = merge_articles(current.articles, incoming) if data.mode == "merge" else incoming
            corpus, dropped = parse_records([asdict(article) for article in merged])
        except ValueError as exc:
            raise ServiceError("INVALID_KNOWLEDGE_ARTICLES", str(exc), 422) from exc

        collection = None
        chroma = None
        staged = {}
        try:
            if not (directory / f"manifest-{current.version}.json").exists():
                publication = getattr(current.vector, "publication", None)
                vectors.write_release(directory, current.articles, publication.collection if publication else None)

            url = os.getenv("COMMERCE_CHROMA_URL")
            digest = version_of(corpus)
            if ((directory / "current.json").exists() and current.version == digest
                    and current.mode == ("hybrid" if url else "lexical")):
                return release_result(current, duplicates + dropped) | {"reloaded": False}
            for filename in (f"corpus-{digest}.json", f"manifest-{digest}.json"):
                path = directory / filename
                staged[path] = path.read_bytes() if path.exists() else None
            if url:
                cache = os.getenv("COMMERCE_EMBED_CACHE", "data-vector/models")
                chroma = vectors.connect(url)
                collection = vectors.build_collection(corpus, chroma, vectors.embedder(cache, offline=True))
            _, pointer = vectors.write_release(directory, corpus, collection, duplicates + dropped)
            snapshot = _activate(knowledge, pointer, directory, actor, "knowledge_publish", current.version)
        except Exception as exc:
            for path, previous in staged.items():
                with suppress(OSError):
                    if previous is None:
                        path.unlink(missing_ok=True)
                    else:
                        vectors.atomic_write(path, previous)
            if collection and chroma is not None:
                with suppress(Exception):
                    chroma.delete_collection(collection)
            raise ServiceError("KNOWLEDGE_PUBLISH_FAILED", "知识发布失败，请检查索引目录及向量服务。", 503) from exc
        return release_result(snapshot, duplicates + dropped)


def versions(knowledge):
    current = knowledge.snapshot
    publication = getattr(current.vector, "publication", None)
    items = [{"version": current.version, "articles": len(current.articles), "mode": current.mode,
              "collection": publication.collection if publication else None, "active": True}]
    archived = []
    for pointer in vectors.index_directory().glob("manifest-*.json"):
        try:
            entry = vectors.Publication.read(pointer)
            if pointer.name != f"manifest-{entry.version}.json" or entry.version == current.version:
                continue
            count = entry.articles if entry.articles is not None else len(load(entry.corpus)[0])
            modified = pointer.stat().st_mtime
        except (OSError, KeyError, TypeError, ValueError):
            continue
        archived.append((modified, {"version": entry.version, "articles": count,
                                   "mode": "hybrid" if entry.collection else "lexical",
                                   "collection": entry.collection, "active": False}))
    items.extend(entry for _, entry in sorted(archived, key=lambda item: item[0], reverse=True))
    return {"current_version": current.version, "items": items}


def activate(knowledge, version, actor):
    with exclusive_release():
        current = knowledge.snapshot
        directory = vectors.index_directory()
        pointer = directory / f"manifest-{version}.json"
        if not pointer.is_file():
            raise ServiceError("KNOWLEDGE_VERSION_NOT_FOUND", "没有找到此知识版本。", 404)
        try:
            if vectors.Publication.read(pointer).version != version:
                raise ValueError("知识版本号不匹配")
            snapshot = _activate(knowledge, pointer, directory, actor, "knowledge_activate", current.version)
        except Exception as exc:
            raise ServiceError("KNOWLEDGE_ACTIVATE_FAILED", "知识版本校验或激活失败，当前版本未切换。", 409) from exc
        return release_result(snapshot)
