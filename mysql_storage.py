"""MySQL connection support for the repositories that use parameterized SQL."""

import re
import sqlite3
from collections.abc import Mapping
from functools import lru_cache

from pymysql import MySQLError
from pymysql.err import IntegrityError as MySQLIntegrityError
from sqlalchemy import create_engine, make_url


DATABASE_ERRORS = (sqlite3.Error, MySQLError)
INTEGRITY_ERRORS = (sqlite3.IntegrityError, MySQLIntegrityError)
NAMED = re.compile(r"(?<!:):([A-Za-z_]\w*)")


def is_mysql(value):
    return str(value).startswith("mysql+pymysql://")


def mysql_url(value):
    url = make_url(value)
    if url.drivername != "mysql+pymysql" or not url.database or not url.username:
        raise ValueError("请使用带数据库名和用户名的 mysql+pymysql URL")
    return url.update_query_dict({"charset": "utf8mb4"})


@lru_cache(maxsize=12)
def engine_for(value):
    return create_engine(mysql_url(value), pool_pre_ping=True, isolation_level="READ COMMITTED",
                         connect_args={"connect_timeout": 5, "read_timeout": 15, "write_timeout": 15})


class Row(Mapping):
    def __init__(self, names, values):
        self.columns = dict(zip(names, values))
        self.values_tuple = values

    def __getitem__(self, key):
        return self.values_tuple[key] if isinstance(key, int) else self.columns[key]

    def __iter__(self):
        return iter(self.columns)

    def __len__(self):
        return len(self.columns)


class Result:
    def __init__(self, cursor):
        self.rowcount = cursor.rowcount
        self.lastrowid = cursor.lastrowid
        names = [column[0] for column in cursor.description or ()]
        self.rows = iter(Row(names, values) for values in cursor.fetchall()) if names else iter(())

    def fetchone(self):
        return next(self.rows, None)

    def fetchall(self):
        return list(self.rows)

    def __iter__(self):
        return self.rows


class MySQLConnection:
    def __init__(self, value):
        self.raw = engine_for(value).raw_connection()

    def execute(self, statement, params=None):
        if statement.strip().upper() == "BEGIN IMMEDIATE":
            # Preserve the existing lock-before-read mutation contract per schema.
            self.execute("START TRANSACTION")
            return self.execute("SELECT id FROM transaction_guard WHERE id=1 FOR UPDATE")
        sql = statement.replace("INSERT OR IGNORE INTO", "INSERT IGNORE INTO")
        if isinstance(params, dict):
            sql = NAMED.sub(r"%(\1)s", sql)
        elif params is not None:
            sql = sql.replace("?", "%s")
        with self.raw.cursor() as cursor:
            cursor.execute(sql, params)
            return Result(cursor)

    def executescript(self, script):
        for statement in script.split(";"):
            if statement.strip():
                self.execute(statement)

    def cursor(self):
        return self.raw.cursor()

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()

    def __enter__(self):
        return self

    def __exit__(self, kind, error, traceback):
        if kind is None:
            self.commit()
        else:
            self.rollback()
