"""Convert UTF-8 Markdown/text into bounded, traceable knowledge chunks."""

import hashlib
import re
from dataclasses import asdict
from pathlib import Path
from .catalog import Article, CATEGORIES


def chunk_document(path, *, category, merchant="", channel="", policy_version="",
                   max_chars=600, overlap=80):
    return chunk_text(path.name, path.read_text(encoding="utf-8-sig"), category=category, merchant=merchant,
                      channel=channel, policy_version=policy_version, max_chars=max_chars, overlap=overlap)


def chunk_text(filename, text, *, category, merchant="", channel="", policy_version="",
               max_chars=600, overlap=80):
    path = Path(filename)
    if category not in CATEGORIES or not 120 <= max_chars <= 2000 or not 0 <= overlap < max_chars // 2:
        raise ValueError("分类、切块长度或重叠长度无效")
    if path.suffix.lower() not in {".md", ".txt"}:
        raise ValueError("目前支持 UTF-8 Markdown 和 TXT；PDF 请先提取并核对文本")
    if not text.strip():
        raise ValueError("文档不能为空")
    document = hashlib.sha256(path.name.encode()).hexdigest()[:16]
    revision = hashlib.sha256(text.encode()).hexdigest()[:16]
    headings, section, sections, start = [], path.stem, [], 1
    lines = text.splitlines(keepends=True)
    body = []
    for number, line in enumerate(lines, 1):
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if heading:
            if body:
                sections.append((section, start, "".join(body)))
            level = len(heading[1])
            headings = headings[:level - 1] + [heading[2]]
            section, start, body = " / ".join(headings), number + 1, []
        else:
            body.append(line)
    if body:
        sections.append((section, start, "".join(body)))
    records = []
    for title, first, content in sections:
        offset = 0
        while offset < len(content):
            end = min(offset + max_chars, len(content))
            if end < len(content):
                # Prefer a paragraph or sentence boundary in the last third.
                boundaries = list(re.finditer(r"\n\s*\n|[。！？；]\s*", content[offset + max_chars * 2 // 3:end]))
                if boundaries:
                    end = offset + max_chars * 2 // 3 + boundaries[-1].end()
            answer = content[offset:end].strip()
            if answer:
                location = f"L{first + content[:offset].count(chr(10))}-L{first + content[:end-1].count(chr(10))}"
                identity = f"{document}:{revision}:{merchant}:{channel}:{policy_version}:{first}:{offset}"
                records.append(asdict(Article(
                    id="doc-" + hashlib.sha256(identity.encode()).hexdigest()[:24], category=category,
                    title=title[:160], keywords=list(dict.fromkeys(word[:80] for word in title.split(" / ")))[:20],
                    answer=answer, source=path.name, merchant=merchant, channel=channel,
                    policy_version=policy_version or revision, document_id=document, source_location=location,
                )))
            if end == len(content):
                break
            offset = max(offset + 1, end - overlap)
    if not records:
        raise ValueError("文档中没有可导入正文")
    return records
