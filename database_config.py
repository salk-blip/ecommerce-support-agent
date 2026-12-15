"""进程环境变量配置；不读取 .env，所有相对路径以项目根目录解析。"""
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, unquote
from urllib.request import url2pathname

BASE_DIR = Path(__file__).resolve().parent
REAL_DB_PATH = BASE_DIR / "tickets.db"
LEGACY_DB_ROOT = Path(r"D:\enterprise-support-agent")


@dataclass(frozen=True)
class DatabaseSettings:
    path: Path | str
    isolated: bool


def is_real_database(path):
    if str(path).startswith("file:"):
        path = url2pathname(unquote(urlsplit(str(path)).path))
    candidate = Path(path).expanduser().resolve()
    real = REAL_DB_PATH.resolve()
    return candidate == real or (candidate.exists() and real.exists() and candidate.samefile(real))


def is_external_database(candidate):
    configured = os.getenv("APP_FORBIDDEN_DB_ROOT", "").strip()
    roots = [LEGACY_DB_ROOT]
    if configured:
        roots.append(Path(configured).expanduser())
    for root in roots:
        if root.is_absolute():
            protected = root.resolve()
            original = protected / "tickets.db"
            if candidate.is_relative_to(protected) or (
                candidate.exists() and original.exists() and candidate.samefile(original)
            ):
                return True
    return False


def get_database_settings():
    mode = os.getenv("APP_ISOLATED", "false").strip().lower()
    if mode not in ("true", "false", "1", "0", "yes", "no"):
        raise RuntimeError("APP_ISOLATED 必须为明确的布尔值。")
    isolated = mode in ("true", "1", "yes")
    mysql = os.getenv("APP_DATABASE_URL", "").strip()
    if mysql:
        from mysql_storage import mysql_url
        app_url = mysql_url(mysql)
        commerce = os.getenv("COMMERCE_DATABASE_URL", "").strip()
        if commerce:
            business_url = mysql_url(commerce)
            if (app_url.host, app_url.port or 3306, app_url.database) == (
                business_url.host, business_url.port or 3306, business_url.database
            ):
                raise RuntimeError("客服与电商业务需要不同的 MySQL 数据库。")
        return DatabaseSettings(mysql, isolated)
    value = os.getenv("APP_DB_PATH", "").strip()
    if isolated and not value:
        raise RuntimeError("隔离模式必须显式指定 APP_DB_PATH。")
    if value == ":memory:" or "://" in value or value.startswith("file:"):
        raise RuntimeError("APP_DB_PATH 必须为 SQLite 文件路径。")
    path = Path(value).expanduser() if value else REAL_DB_PATH
    if not path.is_absolute():
        path = BASE_DIR / path
    path = path.resolve()
    if path.is_dir():
        raise RuntimeError("APP_DB_PATH 不能是目录。")
    if is_external_database(path):
        raise RuntimeError("电商版必须使用独立的客服数据库。")
    if isolated and is_real_database(path):
        raise RuntimeError("隔离模式禁止使用真实 tickets.db。")
    return DatabaseSettings(path=path, isolated=isolated)


def guard_database_connection(path):
    if get_database_settings().isolated and is_real_database(path):
        raise RuntimeError("隔离连接被拒绝：目标为真实数据库。")


SETTINGS = get_database_settings()
