"""Copy one read-only SQLite database into an empty MySQL schema."""

import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import DateTime, MetaData, Table, func, select, text

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mysql_storage import engine_for

TABLES = {
    "support": ("users", "tickets", "audit_logs", "chat_messages", "chat_message_evidence",
                "chat_message_meta", "chat_message_feedback", "chat_sessions", "conversation_states",
                "support_confirmations", "agent_workflows", "support_attachments"),
    "commerce": ("products", "orders", "order_items", "order_operations", "tracking_events", "cases",
                 "case_attachments", "operations", "business_audit", "simulated_payments", "replacement_stock", "automated_cases",
                 "fulfillment_holds", "provider_jobs", "provider_inbox",
                 "sku_details", "sku_inventory", "stock_reservations", "inventory_events",
                 "order_details", "order_changes", "order_cancellations", "cancellation_inbox"),
}


def initialize(scope, url):
    if scope == "support":
        os.environ["APP_DATABASE_URL"] = url
        import auth
        import database
        import ticket

        ticket.init_db()
        auth.init_auth_db()
        database.init_db()
    else:
        from commerce.repository import Repository

        Repository(url, 15).initialize()


def copy(source, scope, url):
    if not source.is_file():
        raise ValueError("SQLite 输入文件不存在")
    engine = engine_for(url)
    metadata = MetaData()
    tables = [Table(name, metadata, autoload_with=engine) for name in TABLES[scope]]
    result = {}
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as origin, engine.begin() as dest:
        origin.row_factory = sqlite3.Row
        origin.execute("BEGIN")
        if origin.execute("PRAGMA quick_check").fetchall()[0][0] != "ok":
            raise ValueError("SQLite 文件完整性检查失败")
        present = {row[0] for row in origin.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not set(TABLES[scope][:3]).issubset(present):
            raise ValueError("SQLite 源文件与所选数据库类型不匹配")
        dest.execute(text("SELECT id FROM transaction_guard WHERE id=1 FOR UPDATE"))
        if any(dest.scalar(select(func.count()).select_from(table)) for table in tables):
            raise ValueError("MySQL 目标已有数据。请选择空库，避免覆盖。")
        for table in tables:
            if table.name not in present:
                continue
            rows = origin.execute(f'SELECT * FROM "{table.name}"')
            dates = {column.name for column in table.c if isinstance(column.type, DateTime)}
            for batch in iter(lambda: rows.fetchmany(250), []):
                records = [{key: datetime.fromisoformat(row[key]) if key in dates and row[key] else row[key]
                            for key in row.keys()} for row in batch]
                dest.execute(table.insert(), records)
            source_count = origin.execute(f'SELECT COUNT(*) FROM "{table.name}"').fetchone()[0]
            if dest.scalar(select(func.count()).select_from(table)) != source_count:
                raise RuntimeError(f"{table.name} 行数不一致，迁移已回滚")
            result[table.name] = source_count
    return result


def main():
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scope", choices=TABLES)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    env_name = "APP_DATABASE_URL" if args.scope == "support" else "COMMERCE_DATABASE_URL"
    url = os.getenv(env_name)
    if not url:
        parser.error(f"请配置 {env_name}")
    initialize(args.scope, url)
    result = copy(args.source, args.scope, url)
    initialize(args.scope, url)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
