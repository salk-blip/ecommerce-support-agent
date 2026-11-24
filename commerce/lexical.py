"""Indexed BM25 retrieval over Chinese bigrams and complete Latin identifiers."""

import re
import sqlite3
import unicodedata
from threading import Lock

from .catalog import SCOPE_FIELDS


def tokens(text):
    for part in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+(?:[-_][a-z0-9]+)*",
                           unicodedata.normalize("NFKC", text).lower()):
        if "\u3400" <= part[0] <= "\u9fff":
            yield from (part[i:i + 2] for i in range(len(part) - 1))
        else:
            yield part


class LexicalIndex:
    def __init__(self, articles):
        self.lock = Lock()
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.executescript("""
            CREATE VIRTUAL TABLE passages USING fts5(
                title, keywords, body, tokenize="unicode61 tokenchars '-_'"
            );
            CREATE TABLE scopes (
                id TEXT, merchant TEXT, channel TEXT, sku TEXT, start_day INT, end_day INT
            );
        """)
        with self.db:
            for rowid, article in enumerate(articles, start=1):
                self.db.execute("INSERT INTO passages(rowid,title,keywords,body) VALUES(?,?,?,?)",
                                (rowid, " ".join(tokens(article.title)), " ".join(tokens(" ".join(article.keywords))),
                                 " ".join(tokens(article.answer))))
                self.db.execute("INSERT INTO scopes(rowid,id,merchant,channel,sku,start_day,end_day) VALUES(?,?,?,?,?,?,?)",
                                (rowid, article.id, article.merchant, article.channel, article.sku,
                                 article.start_day, article.end_day))

    def search(self, query_terms, scope, limit):
        if not query_terms:
            return []
        expression = " OR ".join(f'"{term}"' for term in query_terms)
        filters = [getattr(scope, field) or "" for field in SCOPE_FIELDS]
        with self.lock:
            return [item for item, in self.db.execute("""
                SELECT scopes.id FROM passages JOIN scopes ON scopes.rowid = passages.rowid
                WHERE passages MATCH ? AND merchant IN ('', ?) AND channel IN ('', ?) AND sku IN ('', ?)
                    AND start_day <= ? AND end_day >= ?
                ORDER BY bm25(passages, 4.0, 6.0, 1.0), scopes.id
                LIMIT ?
            """, (expression, *filters, scope.day, scope.day, limit))]
