
import os
import sqlite3
from mysql_schema import USERS
from mysql_storage import DATABASE_ERRORS, INTEGRITY_ERRORS, is_mysql
from errors import sqlite_connection, classify_error

from pathlib import Path
from dotenv import load_dotenv

from datetime import datetime, timedelta, timezone
from jose import JWTError, jwt
from pwdlib import PasswordHash
import ticket

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
# JWT 配置
# 提前加载项目根目录的 .env
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.getenv("JWT_SECRET_KEY")

if not SECRET_KEY:
    raise RuntimeError(
        "请先设置环境变量 JWT_SECRET_KEY"
    )

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60

# 密码哈希配置
password_hash = PasswordHash.recommended()

def hash_password(password: str) -> str:
    """使用 Argon2 加密用户密码。"""

    if not password or len(password) < 8:
        raise ValueError("密码至少需要8个字符")

    return password_hash.hash(password)


def verify_password(
    plain_password: str,
    hashed_password: str,
) -> bool:
    """验证用户密码。"""

    return password_hash.verify(
        plain_password,
        hashed_password,
    )

def create_access_token(
    username: str,
    role: str,
) -> str:
    """生成 JWT 身份令牌。"""

    expire = datetime.now(timezone.utc) + timedelta(
        minutes=ACCESS_TOKEN_EXPIRE_MINUTES
    )

    payload = {
        "sub": username,
        "role": role,
        "exp": expire,
    }

    return jwt.encode(
        payload,
        SECRET_KEY,
        algorithm=ALGORITHM,
    )


def decode_access_token(token: str):
    """验证并解析 JWT 身份令牌。"""

    try:
        payload = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[ALGORITHM],
        )

        username = payload.get("sub")
        role = payload.get("role")

        if not username or role not in ("user", "admin"):
            return None

        return {
            "username": username,
            "role": role,
        }

    except JWTError:
        return None

def init_auth_db():
    """初始化用户数据库表。"""

    with sqlite_connection(ticket.DB_PATH) as conn:
        if is_mysql(ticket.DB_PATH):
            conn.executescript(USERS)
            return
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                created_at TEXT NOT NULL
            )
        """)
        conn.commit()

def register_user(username: str, password: str):
    """注册普通用户。"""

    username = username.strip()

    if not username:
        raise ValueError("用户名不能为空")

    password_hash_value = hash_password(password)

    try:
        with sqlite_connection(ticket.DB_PATH) as conn:
            cursor = conn.execute(
                """
                INSERT INTO users (
                    username,
                    password_hash,
                    role,
                    created_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    username,
                    password_hash_value,
                    "user",
                    datetime.now(timezone.utc).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                ),
            )
            conn.commit()

            return cursor.lastrowid

    except INTEGRITY_ERRORS:
        raise ValueError("用户名已经存在")


def authenticate_user(username: str, password: str):
    """验证用户账号和密码。"""

    with sqlite_connection(ticket.DB_PATH) as conn:
        conn.row_factory = sqlite3.Row

        row = conn.execute(
            """
            SELECT username, password_hash, role
            FROM users
            WHERE username = ?
            """,
            (username.strip(),),
        ).fetchone()

    if row is None:
        return None

    if not verify_password(password, row["password_hash"]):
        return None

    return {
        "username": row["username"],
        "role": row["role"],
    }

if __name__ == "__main__":
    init_auth_db()

    print("用户数据库初始化成功")

oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="/auth/login"
)



def get_current_user(
    token: str = Depends(oauth2_scheme),
):
    """获取当前登录用户，并实时验证数据库中的角色。"""

    # 1. 验证 JWT
    user = decode_access_token(token)

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登录凭证无效或已过期",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 2. 从数据库查询用户最新信息
    try:
        with sqlite_connection(ticket.DB_PATH, timeout=10) as conn:
            conn.row_factory = sqlite3.Row

            row = conn.execute(
                """
                SELECT username, role
                FROM users
                WHERE username = ?
                """,
                (user["username"],),
            ).fetchone()


    except DATABASE_ERRORS as exc:

        raise classify_error(exc) from exc

    # 3. 用户不存在或角色异常
    if row is None or row["role"] not in ("user", "admin"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户不存在或账号状态异常，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 4. 检查 JWT 中的角色是否与数据库一致
    if user["role"] != row["role"]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户角色已变更，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 5. 返回数据库中的最新身份
    return {
        "username": row["username"],
        "role": row["role"],
    }


def require_admin(
    current_user: dict = Depends(get_current_user),
):
    """仅允许管理员访问。"""

    if current_user["role"] != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限不足，需要管理员身份",
        )

    return current_user

def create_admin_user(username: str, password: str):
    """创建管理员账号，仅供受控管理流程使用。"""

    username = username.strip()

    if not username:
        raise ValueError("用户名不能为空")

    password_hash_value = hash_password(password)

    try:
        with sqlite_connection(ticket.DB_PATH) as conn:
            cursor = conn.execute(
                """
                INSERT INTO users (
                    username,
                    password_hash,
                    role,
                    created_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    username,
                    password_hash_value,
                    "admin",
                    datetime.now(timezone.utc).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                ),
            )
            conn.commit()
            return cursor.lastrowid

    except INTEGRITY_ERRORS:
        raise ValueError("用户名已经存在")

