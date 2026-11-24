
import sqlite3
from errors import sqlite_connection

from pathlib import Path
from datetime import datetime
from database_config import SETTINGS
from mysql_schema import TICKETS
from mysql_storage import is_mysql

# 默认数据库保存在项目根目录；显式配置与聊天 ORM 共用同一路径。
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = SETTINGS.path



def init_db():
    """初始化工单数据库和数据表，兼容旧数据库迁移。"""

    with sqlite_connection(DB_PATH) as conn:
        if is_mysql(DB_PATH):
            conn.executescript(TICKETS)
            return

        # 1. 创建工单表
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT '待处理',
                created_at TEXT NOT NULL,
                idempotency_key TEXT
            )
        """)

        # 2. 检查旧数据库是否已经有 idempotency_key 字段
        columns = {
            row[1]
            for row in conn.execute(
                "PRAGMA table_info(tickets)"
            ).fetchall()
        }

        # 3. 如果是旧数据库，则增加字段
        if "idempotency_key" not in columns:
            conn.execute("""
                ALTER TABLE tickets
                ADD COLUMN idempotency_key TEXT
            """)

        # 4. 为幂等键建立唯一索引
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS
            idx_tickets_idempotency_key
            ON tickets(idempotency_key)
        """)

        # 5. 创建审计日志表
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                old_value TEXT,
                new_value TEXT,
                operator TEXT NOT NULL DEFAULT 'system',
                created_at TEXT NOT NULL
            )
        """)

        # 检查审计日志表是否已有幂等键字段
        audit_columns = {
            row[1]
            for row in conn.execute(
                "PRAGMA table_info(audit_logs)"
            ).fetchall()
        }

        # 兼容旧数据库
        if "idempotency_key" not in audit_columns:
            conn.execute("""
                ALTER TABLE audit_logs
                ADD COLUMN idempotency_key TEXT
            """)

        # 为非空幂等键建立唯一索引
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS
            idx_audit_logs_idempotency_key
            ON audit_logs(idempotency_key)
            WHERE idempotency_key IS NOT NULL
        """)

        conn.commit()

def create_audit_log(
    ticket_id: int,
    action: str,
    old_value: str = None,
    new_value: str = None,
    operator: str = "system",
):
    """记录工单操作日志。"""

    with sqlite_connection(DB_PATH) as conn:
        conn.execute(
            """
            INSERT INTO audit_logs (
                ticket_id,
                action,
                old_value,
                new_value,
                operator,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                ticket_id,
                action,
                old_value,
                new_value,
                operator,
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        conn.commit()



def create_ticket(
    username: str,
    title: str,
    description: str,
    idempotency_key: str = None,
) -> int:
    """创建工单，支持幂等操作，并记录审计日志。"""

    username = username.strip()
    title = title.strip()
    description = description.strip()

    if not username or not title or not description:
        raise ValueError("用户名、工单标题和问题描述都不能为空。")

    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with sqlite_connection(DB_PATH, timeout=10) as conn:

        # 1. 获取写锁，避免并发重复创建
        conn.execute("BEGIN IMMEDIATE")

        # 2. 检查这个确认请求是否已经创建过工单
        if idempotency_key:
            existing = conn.execute(
                """
                SELECT id, username, title, description
                FROM tickets
                WHERE idempotency_key = ?
                """,
                (idempotency_key,),
            ).fetchone()

            if existing:
                # 同一个编号不能对应不同的工单内容
                if (
                    existing[1] != username
                    or existing[2] != title
                    or existing[3] != description
                ):
                    raise ValueError("幂等键已被其他工单使用，拒绝重复执行。")

                # 已经创建过，直接返回原工单编号
                return existing[0]

        # 3. 创建工单
        cursor = conn.execute(
            """
            INSERT INTO tickets (
                username,
                title,
                description,
                status,
                created_at,
                idempotency_key
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                username,
                title,
                description,
                "待处理",
                created_at,
                idempotency_key,
            ),
        )

        ticket_id = cursor.lastrowid

        # 4. 同一个事务中写入审计日志
        conn.execute(
            """
            INSERT INTO audit_logs (
                ticket_id,
                action,
                old_value,
                new_value,
                operator,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                ticket_id,
                "create",
                None,
                "待处理",
                username,
                created_at,
            ),
        )

        # 5. 提交事务
        conn.commit()

        return ticket_id



def list_tickets(
    page: int = 1,
    page_size: int = 10,
    keyword: str = None,
    status: str = None,
    owner_username: str = None,
    before_id: int = None,
    keyword_in_username: bool = True,
):
    """支持关键词、状态筛选和分页的工单查询。"""

    if page < 1:
        raise ValueError("页码必须大于等于1")

    if page_size < 1 or page_size > 100:
        raise ValueError("每页数量必须在1到100之间")

    allowed_statuses = ("待处理", "处理中", "已解决")

    if status and status not in allowed_statuses:
        raise ValueError("工单状态不合法")

    conditions = []
    params = []
    if before_id is not None:
        if before_id < 0 or page != 1:
            raise ValueError("游标必须非负，游标分页不能同时使用 page")
        conditions.append("id < ?")
        params.append(before_id if before_id else 9223372036854775807)

    # 用户数据隔离
    if owner_username:
        conditions.append("username = ?")
        params.append(owner_username)

    # 关键词搜索
    if keyword and keyword.strip():
        fields = ("username", "title", "description") if keyword_in_username else ("title", "description")
        conditions.append("(" + " OR ".join(f"{field} LIKE ?" for field in fields) + ")")

        search_value = f"%{keyword.strip()}%"

        params.extend([search_value] * len(fields))

    # 状态筛选
    if status:
        conditions.append("status = ?")
        params.append(status)

    where_sql = ""

    if conditions:
        where_sql = "WHERE " + " AND ".join(conditions)

    offset = (page - 1) * page_size

    with sqlite_connection(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row

        total = conn.execute(
            f"""
            SELECT COUNT(*)
            FROM tickets
            {where_sql}
            """,
            params,
        ).fetchone()[0]

        rows = conn.execute(
            f"""
            SELECT id, username, title, description, status, created_at
            FROM tickets
            {where_sql}
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            params + [page_size, offset],
        ).fetchall()

    result = {
        "items": [dict(row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size,
    }
    if before_id is not None:
        result["next_before_id"] = rows[-1]["id"] if rows else None
    return result

def get_ticket(ticket_id: int):
    """根据工单编号查询工单。"""
    with sqlite_connection(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            """
            SELECT id, username, title, description, status, created_at
            FROM tickets
            WHERE id = ?
            """,
            (ticket_id,),
        ).fetchone()

    return dict(row) if row else None




def update_ticket_status(
    ticket_id: int,
    status: str,
    operator: str = "system",
    idempotency_key: str = None,
) -> bool:
    """更新工单状态，支持幂等执行并记录审计日志。"""

    allowed_statuses = ("待处理", "处理中", "已解决")

    if status not in allowed_statuses:
        raise ValueError(
            f"状态必须是以下之一：{', '.join(allowed_statuses)}"
        )

    if idempotency_key is not None:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("幂等键不能为空。")
        idempotency_key = idempotency_key.strip()

    with sqlite_connection(DB_PATH, timeout=10) as conn:
        conn.row_factory = sqlite3.Row

        # 1. 开启写事务，防止并发重复执行
        conn.execute("BEGIN IMMEDIATE")

        # 2. 检查该幂等键是否已经执行过
        if idempotency_key is not None:
            existing = conn.execute(
                """
                SELECT ticket_id, action, new_value, operator
                FROM audit_logs
                WHERE idempotency_key = ?
                """,
                (idempotency_key,),
            ).fetchone()

            if existing is not None:

                # 同一个幂等键不能用于不同操作
                if (
                    existing["ticket_id"] != ticket_id
                    or existing["action"] != "update_status"
                    or existing["new_value"] != status
                    or existing["operator"] != operator
                ):
                    raise ValueError(
                        "幂等键已被其他更新操作使用，拒绝重复执行。"
                    )

                # 相同操作已经完成，不再更新工单或写入审计日志
                return True

        # 3. 查询工单原来的状态
        row = conn.execute(
            "SELECT status FROM tickets WHERE id = ?",
            (ticket_id,),
        ).fetchone()

        if row is None:
            return False

        old_status = row["status"]

        # 4. 更新工单状态
        conn.execute(
            """
            UPDATE tickets
            SET status = ?
            WHERE id = ?
            """,
            (status, ticket_id),
        )

        # 5. 同一个事务中写入审计日志
        conn.execute(
            """
            INSERT INTO audit_logs (
                ticket_id,
                action,
                old_value,
                new_value,
                operator,
                created_at,
                idempotency_key
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ticket_id,
                "update_status",
                old_status,
                status,
                operator,
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                idempotency_key,
            ),
        )

        # 6. 提交事务
        conn.commit()

    return True


def list_audit_logs(ticket_id: int, before_id: int = None, limit: int = None):
    """查询指定工单的操作日志。"""

    with sqlite_connection(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row

        if before_id is not None or limit is not None:
            limit = 20 if limit is None else limit
            before_id = 0 if before_id is None else before_id
            if before_id < 0 or not 1 <= limit <= 100:
                raise ValueError("审计游标必须非负，limit 必须在 1 到 100 之间")
            # 只读快照保证本次 count 与 items 一致。
            conn.execute("BEGIN")
            total = conn.execute("SELECT COUNT(*) FROM audit_logs WHERE ticket_id=?", (ticket_id,)).fetchone()[0]
            rows = conn.execute(
                "SELECT * FROM audit_logs WHERE ticket_id=? AND id<? ORDER BY id DESC LIMIT ?",
                (ticket_id, before_id or 9223372036854775807, limit),
            ).fetchall()
            return {"items": [dict(row) for row in rows], "total": total, "limit": limit,
                    "next_before_id": rows[-1]["id"] if rows else None}

        rows = conn.execute(
            """
            SELECT *
            FROM audit_logs
            WHERE ticket_id = ?
            ORDER BY id DESC
            """,
            (ticket_id,),
        ).fetchall()

    return [dict(row) for row in rows]
