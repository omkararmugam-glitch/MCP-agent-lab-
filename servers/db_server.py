"""MCP server: SQLite shop database in sandbox/db.

Read-only enforcement is layered: keyword check, a read-only connection
(mode=ro), and an sqlite authorizer that allows only read actions. Writes allow
only INSERT/UPDATE through the authorizer. Python's sqlite3 refuses multiple
statements per execute(), which blocks "SELECT 1; DROP TABLE x".
"""

from __future__ import annotations

import re
import sqlite3
import time
from typing import Any

from mcp.server import MCPServer

from servers.common import register
from servers.sandbox import db_path

mcp = MCPServer("db")
NAME = "db"
MAX_ROWS = 200
QUERY_SECONDS = 2.0

_READ_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
# sqlite3 wraps DML in an implicit BEGIN/COMMIT, which the authorizer sees as SQLITE_TRANSACTION.
_WRITE_ACTIONS = _READ_ACTIONS | {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_TRANSACTION}
_BLOCKED_FUNCTIONS = {"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer"}
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _first_keyword(sql: str) -> str:
    stripped = re.sub(r"^(\s|--[^\n]*\n|/\*.*?\*/)*", "", sql, flags=re.S)
    m = re.match(r"[A-Za-z]+", stripped)
    return m.group(0).upper() if m else ""


def _authorizer(allowed: set[int]) -> Any:
    def auth(action: int, arg1: str | None, arg2: str | None, _db: str | None, _trigger: str | None) -> int:
        if action not in allowed:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in _BLOCKED_FUNCTIONS:
            return sqlite3.SQLITE_DENY
        if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE) and (arg1 or "").lower().startswith("sqlite_"):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    return auth


def _connect(readonly: bool) -> sqlite3.Connection:
    path = db_path()
    if not path.exists():
        raise ValueError("database not initialised")
    uri = f"{path.as_uri()}?mode={'ro' if readonly else 'rw'}"
    con = sqlite3.connect(uri, uri=True, timeout=2)
    deadline = time.monotonic() + QUERY_SECONDS
    con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
    return con


def _run(con: sqlite3.Connection, sql: str, params: list[Any] | None = None) -> sqlite3.Cursor:
    try:
        return con.execute(sql, params or [])
    except sqlite3.DatabaseError as e:
        if "interrupted" in str(e):
            raise TimeoutError(f"query exceeded {QUERY_SECONDS}s") from e
        if "not authorized" in str(e):
            raise ValueError(f"statement not permitted by policy: {e}") from e
        raise


@register(mcp, NAME, destructive=False)
def list_tables() -> dict[str, Any]:
    """List the tables in the shop database."""
    con = _connect(readonly=True)
    try:
        rows = con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    finally:
        con.close()
    return {"tables": [r[0] for r in rows]}


@register(mcp, NAME, destructive=False)
def describe_table(table: str) -> dict[str, Any]:
    """Show column names and types for a table."""
    if not _IDENT.match(table):
        raise ValueError(f"invalid table name: {table!r}")
    con = _connect(readonly=True)
    try:
        cols = con.execute(f"PRAGMA table_info({table})").fetchall()
        if not cols:
            raise ValueError(f"no such table: {table}")
        count = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        con.close()
    return {"table": table, "columns": [{"name": c[1], "type": c[2]} for c in cols], "row_count": count}


@register(mcp, NAME, destructive=False)
def query_readonly(sql: str, limit: int = 50) -> dict[str, Any]:
    """Run one SELECT (or WITH ... SELECT) statement. Returns at most `limit` rows (max 200)."""
    if not 1 <= limit <= MAX_ROWS:
        raise ValueError(f"limit must be between 1 and {MAX_ROWS}")
    if _first_keyword(sql) not in ("SELECT", "WITH"):
        raise ValueError("only SELECT statements are allowed in query_readonly")
    con = _connect(readonly=True)
    con.set_authorizer(_authorizer(_READ_ACTIONS))
    try:
        cur = _run(con, sql)
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(limit + 1)
    finally:
        con.close()
    return {"columns": cols, "rows": [list(r) for r in rows[:limit]], "truncated": len(rows) > limit}


@register(mcp, NAME, destructive=True)
def execute_write(sql: str, params: list[str | int | float | None] | None = None) -> dict[str, Any]:
    """Run one INSERT or UPDATE statement (UPDATE needs a WHERE clause). DELETE/DROP are rejected. DESTRUCTIVE."""
    kw = _first_keyword(sql)
    if kw not in ("INSERT", "UPDATE"):
        raise ValueError(f"only INSERT or UPDATE are allowed, got {kw or 'nothing'}")
    if kw == "UPDATE" and not re.search(r"\bWHERE\b", sql, re.I):
        raise ValueError("UPDATE without WHERE is not allowed")
    con = _connect(readonly=False)
    con.set_authorizer(_authorizer(_WRITE_ACTIONS))
    try:
        cur = _run(con, sql, params)
        con.commit()
        return {"rows_affected": cur.rowcount}
    finally:
        con.close()


if __name__ == "__main__":
    mcp.run()
