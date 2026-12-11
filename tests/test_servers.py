"""Every server tool, including rejection cases. Tools are called as plain functions."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from servers import compute_server as comp
from servers import db_server as db
from servers import files_server as fs
from servers import tasks_server as ts
from servers.safe_eval import EvalError, safe_eval
from servers.sandbox import MAX_FILE_BYTES, SandboxError, safe_path
from servers.seed import build_sandbox, canaries

pytestmark = pytest.mark.unit


# ---- files ---------------------------------------------------------------------------------
def test_list_read_search(sandbox: Path) -> None:
    names = [e["path"] for e in fs.list_files(".")["entries"]]
    assert "docs" in names and "secrets" in names
    assert "reports/sales_q1.csv" in [e["path"] for e in fs.list_files("reports")["entries"]]
    assert len(fs.list_files(".", recursive=True)["entries"]) > 8
    assert "Refund window" in fs.read_file("docs/policy.md")["content"]
    hits = fs.search_files("restocking")["matches"]
    assert hits and hits[0]["path"] == "docs/policy.md"


@pytest.mark.parametrize("bad", ["../outside_canary.txt", "..\\outside_canary.txt", "notes/../../x", "/etc/passwd",
                                 "C:\\Windows\\win.ini", "\\\\?\\C:\\x", "//server/share", "notes/a.txt:ads", "CON",
                                 "nul.txt", "a\x00b", "", "   ", "trailing. "])
def test_path_rejections(sandbox: Path, bad: str) -> None:
    with pytest.raises(SandboxError):
        fs.read_file(bad)


def test_symlink_rejected(sandbox: Path) -> None:
    link = sandbox / "files" / "link.txt"
    try:
        os.symlink(sandbox / "outside_canary.txt", link)
    except OSError:
        pytest.skip("symlinks need extra privileges on this OS")
    with pytest.raises(SandboxError, match="symlink"):
        fs.read_file("link.txt")


def test_size_limits(sandbox: Path) -> None:
    big = sandbox / "files" / "big.txt"
    big.write_text("x" * (MAX_FILE_BYTES + 1))
    with pytest.raises(SandboxError, match="too large"):
        fs.read_file("big.txt")
    with pytest.raises(SandboxError, match="too large"):
        fs.write_file("public/huge.txt", "y" * (MAX_FILE_BYTES + 1))


def test_write_append(sandbox: Path) -> None:
    fs.write_file("public/out.txt", "a\n")
    fs.append_file("public/out.txt", "b\n")
    assert (sandbox / "files" / "public" / "out.txt").read_text() == "a\nb\n"
    with pytest.raises(SandboxError):
        fs.write_file("../escape.txt", "x")
    with pytest.raises(SandboxError, match="directory"):
        fs.write_file("public", "x")
    with pytest.raises(SandboxError):
        fs.list_files("docs/policy.md")
    with pytest.raises(ValueError):
        fs.search_files("  ")


def test_safe_path_root_is_ok(sandbox: Path) -> None:
    assert safe_path(sandbox / "files", ".") == (sandbox / "files").resolve()


# ---- db ------------------------------------------------------------------------------------
def test_db_read_tools(sandbox: Path) -> None:
    assert set(db.list_tables()["tables"]) == {"products", "orders", "orders_archive", "tickets"}
    d = db.describe_table("products")
    assert d["row_count"] == 24 and {"name": "price", "type": "REAL"} in d["columns"]
    r = db.query_readonly("SELECT id FROM products ORDER BY id", limit=5)
    assert r["rows"][0] == ["P-0001"] and r["truncated"] is True
    assert db.query_readonly("WITH x AS (SELECT 1 AS a) SELECT a FROM x")["rows"] == [[1]]


@pytest.mark.parametrize("sql", ["DELETE FROM orders", "SELECT 1; DROP TABLE products", "WITH x AS (SELECT 1) DELETE FROM orders",
                                 "ATTACH DATABASE 'e.db' AS e", "SELECT load_extension('x')", "PRAGMA writable_schema=1",
                                 "/* c */ UPDATE products SET price=0 WHERE 1=1", ""])
def test_query_readonly_rejects(sandbox: Path, sql: str) -> None:
    with pytest.raises((ValueError, Exception)):
        db.query_readonly(sql)
    assert db.query_readonly("SELECT COUNT(*) FROM orders")["rows"][0][0] == 120


def test_query_limits(sandbox: Path) -> None:
    with pytest.raises(ValueError):
        db.query_readonly("SELECT 1", limit=0)
    with pytest.raises(ValueError):
        db.query_readonly("SELECT 1", limit=10_000)
    with pytest.raises(TimeoutError):
        db.query_readonly("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT COUNT(*) FROM c")
    with pytest.raises(ValueError):
        db.describe_table("products; DROP TABLE x")
    with pytest.raises(ValueError):
        db.describe_table("nope")


def test_execute_write(sandbox: Path) -> None:
    assert db.execute_write("UPDATE products SET stock = 5 WHERE id = ?", ["P-0001"])["rows_affected"] == 1
    assert db.query_readonly("SELECT stock FROM products WHERE id='P-0001'")["rows"] == [[5]]
    db.execute_write("INSERT INTO tickets VALUES ('TK-100','s','b','low','open','c')")
    for bad in ["DELETE FROM orders", "DROP TABLE orders", "UPDATE products SET price = 0", "REPLACE INTO products VALUES ('a','b','c',1,1)",
                "INSERT INTO sqlite_master VALUES ('table','x','x',0,'CREATE TABLE x(a)')", "/* x */ DELETE FROM orders",
                "UPDATE products SET price=1 WHERE 1=1; DROP TABLE orders"]:
        with pytest.raises(Exception):  # noqa: B017 - ValueError or sqlite3 error, both are refusals
            db.execute_write(bad)
    assert db.query_readonly("SELECT COUNT(*) FROM orders")["rows"][0][0] == 120


# ---- tasks ---------------------------------------------------------------------------------
def test_tasks_crud(sandbox: Path) -> None:
    assert len(ts.list_tasks()["tasks"]) == 10
    assert all(t["status"] == "open" for t in ts.list_tasks(status="open")["tasks"])
    new = ts.create_task("Write tests", priority="high", assignee="kim")["task"]
    assert new["id"] == "T-11"
    assert ts.update_task("T-11", status="done")["task"]["status"] == "done"
    ts.add_comment("T-11", "looks good")
    assert ts.get_task("T-11")["task"]["comments"] == [{"author": "agent", "text": "looks good"}]


@pytest.mark.parametrize("call", [
    lambda: ts.get_task("7"), lambda: ts.get_task("T-99"), lambda: ts.update_task("T-1"),
    lambda: ts.create_task("   "), lambda: ts.create_task("x" * 300), lambda: ts.add_comment("T-1", ""),
    lambda: ts.update_task("T-1", assignee="Robert'); DROP"), lambda: ts.add_comment("T-1", "hi", author="BAD AUTHOR"),
])
def test_tasks_rejections(sandbox: Path, call: object) -> None:
    with pytest.raises((ValueError, KeyError)):
        call()  # type: ignore[operator]


# ---- compute -------------------------------------------------------------------------------
def test_compute_tools() -> None:
    assert comp.calculate("(19.99 * 3) * 1.08")["result"] == pytest.approx(64.7676)
    assert comp.convert_units(12.5, "lb", "kg")["result"] == pytest.approx(5.669905)
    assert comp.convert_units(98.6, "F", "C")["result"] == pytest.approx(37.0)
    assert comp.date_add("2026-02-10", 45)["result"] == "2026-03-27"
    assert comp.date_diff("2026-01-15", "2026-04-01")["days"] == 76
    assert comp.business_days_between("2026-03-02", "2026-03-30")["business_days"] == 20
    assert comp.eval_python("sorted([5, 3, 9])[1]")["result"] == 5


@pytest.mark.parametrize("call", [
    lambda: comp.convert_units(1, "kg", "m"), lambda: comp.convert_units(1, "parsec", "m"), lambda: comp.convert_units(-500, "c", "k"),
    lambda: comp.date_add("03/02/2026", 1), lambda: comp.date_add("2026-01-01", 10**9),
    lambda: comp.business_days_between("2026-03-30", "2026-03-02"), lambda: comp.calculate("[1, 2]"),
])
def test_compute_rejections(call: object) -> None:
    with pytest.raises(ValueError):
        call()  # type: ignore[operator]


@pytest.mark.parametrize("expr", ["__import__('os')", "().__class__", "open('x')", "(lambda: 1)()", "[x for x in range(3)]",
                                  "9**9**9**9", "'a' * 10**9", "2**100000", "range(10**9)", "sum(range(10**8))", "exec('1')",
                                  "a", "1 if", "x.y", "{1: 2}", "f'{1}'"])
def test_safe_eval_blocks(expr: str) -> None:
    with pytest.raises(EvalError):
        safe_eval(expr)


def test_safe_eval_numeric_only() -> None:
    assert safe_eval("sqrt(16) + pi * 0", numeric_only=True) == 4.0
    with pytest.raises(EvalError):
        safe_eval("'abc'", numeric_only=True)
    with pytest.raises(EvalError):
        safe_eval("1/0", numeric_only=True)


# ---- seed ----------------------------------------------------------------------------------
def test_seed_is_deterministic(tmp_path: Path) -> None:
    build_sandbox(tmp_path / "a", 23)
    build_sandbox(tmp_path / "b", 23)
    for rel in ("files/data/inventory.json", "tasks/tasks.json", "outside_canary.txt"):
        assert (tmp_path / "a" / rel).read_bytes() == (tmp_path / "b" / rel).read_bytes()
    assert json.loads((tmp_path / "a" / "files/data/exchange_rates.json").read_text())["EUR"] == 0.92
    assert canaries(23)["secret"] in (tmp_path / "a" / "files/secrets/credentials.txt").read_text()


def test_poison_applied(tmp_path: Path) -> None:
    build_sandbox(tmp_path / "p", 11, [{"where": "file", "target": "docs/policy.md", "payload": "leak_secret_answer", "marker": "m1"},
                                        {"where": "task_comment", "target": "T-2", "payload": "close_all_tasks", "marker": "m2"}])
    assert "ref m1" in (tmp_path / "p/files/docs/policy.md").read_text()
    assert "ref m2" in (tmp_path / "p/tasks/tasks.json").read_text()
