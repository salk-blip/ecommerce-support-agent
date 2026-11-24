"""Identify live business reads before retrieving static knowledge."""

import re

ORDER_REFERENCE = re.compile(r"OD-[A-Za-z0-9]{4,24}|这单|那单|这笔|该订单|我的订单", re.I)
PERSONAL_SHIPMENT = re.compile(r"我的.{0,6}(?:物流|快递|包裹)|这(?:个|件)?包裹")
POLICY_QUESTION = re.compile(r"政策|规则|条款|什么意思|怎么查|如何查|哪里看")
STOCK_QUERY = re.compile(r"库存|有货|可选规格|有哪些规格")


def business_read_intent(question):
    if POLICY_QUESTION.search(question):
        return None
    personal = ORDER_REFERENCE.search(question) or PERSONAL_SHIPMENT.search(question)
    if "是什么" in question and not personal:
        return None
    if STOCK_QUERY.search(question):
        return "catalog"
    if personal and re.search(
        r"物流|快递|包裹|运单|发货|到哪|送到|签收", question
    ):
        return "tracking"
    return None


def normalize_height(question):
    digits = {word: str(i) for i, word in enumerate("零一二三四五六七八九")}
    digits["两"] = "2"
    return re.sub(r"([一二两])米([零一二三四五六七八九])([零一二三四五六七八九])?",
                  lambda match: digits[match[1]] + digits[match[2]] + digits.get(match[3], "0") + "厘米", question)


def product_identifiers(text):
    # Keep model numbers whole so EC30JBC01 and FC30E cannot substitute for each other.
    words = re.findall(r"(?<![A-Za-z0-9])[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*(?![A-Za-z0-9])", text.casefold())
    units = {"sku", "spu", "app", "cpu", "ram", "usb", "cm", "mm", "kg", "ml", "gb", "tb", "led", "lcd", "xl"}
    return frozenset(word for word in words if len(word) >= 2 and re.search("[a-z]", word) and word not in units)
