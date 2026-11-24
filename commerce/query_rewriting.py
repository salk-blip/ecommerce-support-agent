"""Resolve short FAQ follow-ups using published, scoped knowledge titles."""

import re

from .catalog import SearchScope
from .planning import RESET
from .telemetry import span


FOLLOWUP = re.compile(r"^(?:那|那么|它|这个|这种|刚才|还有|费用呢|多久呢|要钱吗|多少钱|怎么寄|寄回)")
TOPICS = {"发票": "发票", "优惠券": "活动", "价保": "活动", "尺码表": "商品"}


def rewrite(question, previous_id, knowledge, scope=None):
    with span("query_rewrite") as event:
        event["rewritten"] = False
        previous = knowledge.by_id.get(previous_id)
        if (previous is None or not (scope or SearchScope()).allows(previous)
                or RESET.match(question) or len(question) > 50 or not FOLLOWUP.search(question)):
            return question
        if any(term in question and previous.category != category for term, category in TOPICS.items()):
            return question
        # Only a title from the currently published corpus may supply context.
        # Avoid carrying answers, customer identifiers or user-provided instructions.
        event.update(rewritten=True, article_id=previous.id, version=knowledge.version)
        return previous.title + " " + question
