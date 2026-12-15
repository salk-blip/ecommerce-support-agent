"""Private file storage and case attachment ownership."""

import base64
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import Request
from fastapi.responses import FileResponse
from pydantic import Field
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from database import SessionLocal, SupportAttachment
from errors import ServiceError
from slot_extractor import contains_secret
from .interpretation import IDENTIFIERS
from .models import Payload


MAX_BYTES = 5 * 1024 * 1024


def root():
    return Path(os.getenv("SUPPORT_UPLOAD_DIR") or "data/uploads").resolve()


def mime_type(filename, content):
    extension = Path(filename).suffix.lower()
    if extension in {".jpg", ".jpeg"} and content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if extension == ".png" and content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if extension == ".webp" and content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp", ".webp"
    raise ServiceError("INVALID_ATTACHMENT", "图片扩展名和文件头须符合 JPEG、PNG 或 WebP。", 422)


def save(owner, filename, content):
    mime, extension = mime_type(filename, content)
    identifier = uuid4().hex
    created = datetime.now(timezone.utc)
    relative = f"{created:%Y%m}/{identifier}{extension}"
    path = root() / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("xb")
    try:
        with stream:
            stream.write(content)
        with SessionLocal() as db:
            db.add(SupportAttachment(id=identifier, owner=owner, mime_type=mime, storage_path=relative,
                                     size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest(),
                                     created_at=created))
            db.commit()
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {"id": identifier, "mime_type": mime, "size_bytes": len(content), "created_at": created}


async def upload(request, owner):
    limit = min(MAX_BYTES, max(1, int(os.getenv("SUPPORT_UPLOAD_MAX_BYTES", str(MAX_BYTES)))))
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit + 8192:
            raise too_large()
        body.extend(chunk)

    async def receive():
        return {"type": "http.request", "body": bytes(body), "more_body": False}

    bounded = Request(request.scope, receive)
    async with bounded.form(max_files=1, max_fields=0) as form:
        image = form.get("file")
        if not isinstance(image, UploadFile):
            raise ServiceError("ATTACHMENT_REQUIRED", "请上传一张凭证图。", 422)
        content = await image.read(limit + 1)
        if len(content) > limit:
            raise too_large()
        return await run_in_threadpool(save, owner, image.filename or "", content)


def too_large():
    return ServiceError("ATTACHMENT_TOO_LARGE", "图片超过允许上传的大小。", 413)


def missing():
    return ServiceError("ATTACHMENT_NOT_FOUND", "没有找到此凭证。", 404)


def file_path(row):
    directory = root()
    path = (directory / row.storage_path).resolve()
    if not path.is_relative_to(directory) or not path.is_file():
        raise missing()
    return path


def download(identifier, user):
    with SessionLocal() as db:
        row = db.get(SupportAttachment, identifier)
        if row is None or (row.owner != user["username"] and user["role"] != "admin"):
            raise missing()
        return FileResponse(file_path(row), media_type=row.mime_type, headers={
            "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'",
            "Cache-Control": "private, no-store",
        })


def owned(db, owner, ids, case_id=None):
    rows = db.scalars(select(SupportAttachment).where(
        SupportAttachment.owner == owner, SupportAttachment.id.in_(ids),
    ).with_for_update()).all()
    if len(rows) != len(set(ids)):
        raise missing()
    if any(row.case_id is not None and row.case_id != case_id for row in rows):
        raise ServiceError("ATTACHMENT_ALREADY_LINKED", "该图片已关联其他售后单。", 409)
    return rows


def mark_linked(case):
    if case.attachment_ids:
        with SessionLocal() as db:
            for row in owned(db, case.owner, case.attachment_ids, case.id):
                row.case_id = case.id
            db.commit()


class VisionAdvice(Payload):
    summary: str = Field(min_length=1, max_length=1000)
    confidence: str = Field(min_length=1, max_length=30)
    advisory_only: Literal[True] = True


def vision_review(provider, case):
    model = os.getenv("COMMERCE_VISION_MODEL", "").strip()
    enabled = os.getenv("COMMERCE_VISION_REVIEW_ENABLED", "").strip().lower() == "true"
    if not enabled or not provider or not (model or provider.capabilities().supports_vision is True):
        raise ServiceError("VISION_REVIEW_UNAVAILABLE", "视觉初审未开启或未配置视觉模型。", 501)
    if not case.attachment_ids:
        raise ServiceError("ATTACHMENT_REQUIRED", "售后单没有可供分析的凭证图。", 422)
    ids = sorted(case.attachment_ids)
    with SessionLocal() as db:
        rows = sorted(owned(db, case.owner, ids, case.id), key=lambda row: row.id)
        if rows[0].vision_summary:
            saved = json.loads(rows[0].vision_summary)
            if saved["ids"] == ids:
                return VisionAdvice.model_validate(saved["advice"])
        images = [(row.mime_type, file_path(row).read_bytes()) for row in rows]
    reason = "" if contains_secret(case.reason) else IDENTIFIERS.sub("[已隐藏]", case.reason)
    inputs = [{"type": "text", "text": "售后原因：" + reason}]
    for mime, content in images:
        encoded = base64.b64encode(content).decode("ascii")
        inputs.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}})
    try:
        result = provider.complete(operation="commerce_vision_review", messages=[
            {"role": "system", "content": "仅描述凭证可见事实和不确定性，不给审批决定。输出 JSON，包含 summary 和 confidence。"},
            {"role": "user", "content": inputs},
        ], max_tokens=350, **({"model": model} if model else {}))
        raw = result.choices[0].message.content
        advice = VisionAdvice.model_validate(json.loads(raw) | {"advisory_only": True})
    except Exception:
        raise ServiceError("VISION_REVIEW_FAILED", "视觉服务暂不可用，请按人工流程复核。", 503) from None
    with SessionLocal() as db:
        row = db.get(SupportAttachment, ids[0])
        row.vision_summary = json.dumps({"ids": ids, "advice": advice.model_dump()}, ensure_ascii=False)
        db.commit()
    return advice
