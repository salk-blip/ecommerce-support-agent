"""Deterministic extraction of identifiers and user-supplied sale details."""

import re
from dataclasses import dataclass

ORDER_NUMBER = re.compile(r"(?<![A-Z0-9])OD-[A-Z0-9]{4,24}(?![A-Z0-9])", re.I)
CASE_NUMBER = re.compile(r"(?<![A-Z0-9])AS-[A-Z0-9]{4,24}(?![A-Z0-9])", re.I)
PRODUCT_CODE = re.compile(r"(?:SKU|商品编号)\s*[：:= ]*([A-Z0-9][-A-Z0-9]{1,31})", re.I)
REPLACEMENT_CODE = re.compile(r"(?:换成|换为|替换商品|替换规格|新SKU)\s*(?:SKU\s*)?[：:= ]*([A-Z0-9][-A-Z0-9]{1,31})", re.I)
NEGATION = re.compile(r"(?:不是|别查|不要查)\s*$")
REASON = re.compile(r"(?:原因(?:是|为|[：:])?|因为)\s*([^。！？\n]{2,300})")

def _identifiers(pattern, question):
    return {match.group().upper(): match.group() for match in pattern.finditer(question)
            if not NEGATION.search(question[:match.start()])}


def _kind(question):
    if "换货" in question and "退换货" not in question:
        return "exchange", "换货"
    if "退货退款" in question or "退货" in question:
        return "return_refund", "退货退款" if "退货退款" in question else "退货"
    if "仅退款" in question:
        return "refund", "仅退款"
    return None


@dataclass(frozen=True)
class Entities:
    orders: dict
    cases: dict
    sku: re.Match | None
    replacement: re.Match | None
    reason: re.Match | None
    kind: tuple[str, str] | None


def extract_entities(question):
    sku = PRODUCT_CODE.search(question)
    replacement = REPLACEMENT_CODE.search(question)
    if sku and replacement and replacement.start() <= sku.start() < replacement.end():
        sku = None
    return Entities(
        orders=_identifiers(ORDER_NUMBER, question),
        cases=_identifiers(CASE_NUMBER, question),
        sku=sku, replacement=replacement, reason=REASON.search(question), kind=_kind(question),
    )
