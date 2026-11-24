"""FastAPI entry point for the independent commerce support project."""

import os
from pathlib import Path

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
os.environ.setdefault("APP_ISOLATED", "true")
os.environ.setdefault("APP_DB_PATH", str(ROOT / "data" / "support.db"))
original = Path(r"D:\enterprise-support-agent")
target = (ROOT / os.environ["APP_DB_PATH"]).resolve()
if not os.getenv("APP_DATABASE_URL") and original.is_absolute() and (
    target.is_relative_to(original.resolve())
    or (target.exists() and (original / "tickets.db").exists() and target.samefile(original / "tickets.db"))
):
    raise RuntimeError("电商版必须使用独立的客服数据库。")

if len(os.environ.get("JWT_SECRET_KEY", "")) < 32:
    raise RuntimeError("请设置至少 32 个字符的 JWT_SECRET_KEY。")

from commerce.gateway import create_app

app = create_app()
