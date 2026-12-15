"""Normalize an authorized FAQ corpus before it is indexed or published."""

import hashlib
import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from slot_extractor import contains_secret


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CORPUS = ROOT / "knowledge_base" / "commerce.json"
CATEGORIES = frozenset({"商品", "订单", "物流", "取消与改址", "退换货", "退款", "活动", "发票"})
SCOPE_FIELDS = ("merchant", "channel", "sku")
INDEX_SCHEMA = 2
BUSINESS_TZ = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class SearchScope:
    merchant: str | None = None
    channel: str | None = None
    sku: str | None = None
    on: date = field(default_factory=lambda: datetime.now(BUSINESS_TZ).date())

    @property
    def day(self):
        return self.on.toordinal()

    def allows(self, article):
        return (all(getattr(article, field) in ("", getattr(self, field)) for field in SCOPE_FIELDS)
                and article.start_day <= self.day <= article.end_day)

    def chroma_filter(self):
        clauses = []
        for scope_field in SCOPE_FIELDS:
            value = getattr(self, scope_field)
            clauses.append({scope_field: {"$in": ["", value]}} if value else {scope_field: ""})
        return {"$and": [*clauses, {"start_day": {"$lte": self.day}}, {"end_day": {"$gte": self.day}}]}


@dataclass(frozen=True)
class Article:
    id: str
    category: str
    title: str
    keywords: tuple[str, ...]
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

    @property
    def passage(self):
        return f"{self.title} {' '.join(self.keywords)} {self.answer}"

    @property
    def start_day(self):
        return date.fromisoformat(self.effective_from).toordinal() if self.effective_from else 1

    @property
    def end_day(self):
        return date.fromisoformat(self.effective_until).toordinal() if self.effective_until else date.max.toordinal()


def clean(value, limit):
    if not isinstance(value, str):
        raise ValueError("知识字段必须是文本")
    value = " ".join(unicodedata.normalize("NFKC", value).split())
    if not 0 < len(value) <= limit or contains_secret(value):
        raise ValueError("知识字段为空、超长或含凭据信息")
    return value


def load(path):
    raw = path.read_text(encoding="utf-8-sig")
    records = ([json.loads(line) for line in raw.splitlines() if line.strip()]
               if path.suffix.lower() == ".jsonl" else json.loads(raw))
    return parse_records(records)


def parse_records(records):
    if not isinstance(records, list) or not records:
        raise ValueError("知识文件必须包含至少一条记录")
    articles = {}
    seen = set()
    for row_number, row in enumerate(records, 1):
        try:
            if not isinstance(row["keywords"], (list, tuple)):
                raise ValueError("关键词必须为数组")
            article = Article(
                id=clean(row["id"], 100), category=clean(row["category"], 20), title=clean(row["title"], 160),
                keywords=tuple(dict.fromkeys(clean(word, 80) for word in row["keywords"])),
                answer=clean(row["answer"], 2400), source=clean(row.get("source", "电商帮助中心"), 160),
                **{key: clean(row[key], 100) for key in (*SCOPE_FIELDS, "effective_from", "effective_until",
                                                        "policy_version", "document_id", "source_location") if row.get(key) not in (None, "")},
            )
            if article.start_day > article.end_day:
                raise ValueError("生效日不得晚于截止日")
            if (not re.fullmatch(r"[A-Za-z0-9_-]+", article.id) or article.category not in CATEGORIES
                    or len(article.keywords) > 40):
                raise ValueError("文章编号、八类标签或关键词不符合要求")
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise ValueError(f"知识记录 {row_number} 无法通过校验") from exc
        if article.id in articles:
            if article != articles[article.id]:
                raise ValueError(f"文章编号 {article.id} 存在冲突")
            continue
        identity = (article.category, article.title, article.answer, article.merchant, article.channel, article.sku,
                    article.effective_from, article.effective_until, article.policy_version)
        if identity in seen:
            continue
        seen.add(identity)
        articles[article.id] = article
    return list(articles.values()), len(records) - len(articles)


def canonical(articles):
    records = []
    for article in articles:
        row = asdict(article)
        for key in ("document_id", "source_location"):
            if not row[key]:
                del row[key]  # Preserve existing publication hashes.
        records.append(row)
    return json.dumps(records, ensure_ascii=False, sort_keys=True).encode("utf-8")


def version_of(articles):
    return hashlib.sha256(canonical(articles)).hexdigest()[:16]
