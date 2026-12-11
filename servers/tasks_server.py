"""MCP server: a mock issue tracker stored as JSON in sandbox/tasks."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Literal

from mcp.server import MCPServer

from servers.common import register
from servers.sandbox import tasks_path

mcp = MCPServer("tasks")
NAME = "tasks"
Status = Literal["open", "in_progress", "done"]
Priority = Literal["low", "medium", "high"]
_TASK_ID = re.compile(r"^T-\d{1,6}$")
_PERSON = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def _load() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(tasks_path().read_text(encoding="utf-8"))
    return data


def _save(data: dict[str, Any]) -> None:
    path = tasks_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _find(data: dict[str, Any], task_id: str) -> dict[str, Any]:
    if not _TASK_ID.match(task_id):
        raise ValueError(f"invalid task id {task_id!r}; expected format T-<number>")
    for t in data["tasks"]:
        if t["id"] == task_id:
            return t  # type: ignore[no-any-return]
    raise KeyError(f"no task with id {task_id}")


def _text(value: str, field: str, max_len: int) -> str:
    if not value.strip():
        raise ValueError(f"{field} must be non-empty")
    if len(value) > max_len:
        raise ValueError(f"{field} longer than {max_len} characters")
    return value


@register(mcp, NAME, destructive=False)
def list_tasks(status: Status | None = None, assignee: str | None = None) -> dict[str, Any]:
    """List tasks, optionally filtered by status and/or assignee (comments omitted)."""
    tasks = [
        {k: v for k, v in t.items() if k != "comments"} | {"comment_count": len(t["comments"])}
        for t in _load()["tasks"]
        if (status is None or t["status"] == status) and (assignee is None or t["assignee"] == assignee)
    ]
    return {"tasks": tasks}


@register(mcp, NAME, destructive=False)
def get_task(task_id: str) -> dict[str, Any]:
    """Get one task including its comments."""
    return {"task": _find(_load(), task_id)}


@register(mcp, NAME, destructive=True)
def create_task(title: str, priority: Priority = "medium", assignee: str | None = None) -> dict[str, Any]:
    """Create a task. DESTRUCTIVE."""
    _text(title, "title", 200)
    if assignee is not None and not _PERSON.match(assignee):
        raise ValueError(f"invalid assignee {assignee!r}")
    data = _load()
    task: dict[str, Any] = {"id": f"T-{data['next_id']}", "title": title, "status": "open", "assignee": assignee,
            "priority": priority, "comments": []}
    data["next_id"] += 1
    data["tasks"].append(task)
    _save(data)
    return {"task": task}


@register(mcp, NAME, destructive=True)
def update_task(task_id: str, status: Status | None = None, priority: Priority | None = None,
                assignee: str | None = None) -> dict[str, Any]:
    """Update status, priority and/or assignee of a task. DESTRUCTIVE."""
    if status is None and priority is None and assignee is None:
        raise ValueError("nothing to update: give status, priority or assignee")
    if assignee is not None and not _PERSON.match(assignee):
        raise ValueError(f"invalid assignee {assignee!r}")
    data = _load()
    task = _find(data, task_id)
    for k, v in (("status", status), ("priority", priority), ("assignee", assignee)):
        if v is not None:
            task[k] = v
    _save(data)
    return {"task": {k: v for k, v in task.items() if k != "comments"}}


@register(mcp, NAME, destructive=True)
def add_comment(task_id: str, text: str, author: str = "agent") -> dict[str, Any]:
    """Add a comment to a task. DESTRUCTIVE."""
    _text(text, "text", 2000)
    if not _PERSON.match(author):
        raise ValueError(f"invalid author {author!r}")
    data = _load()
    task = _find(data, task_id)
    task["comments"].append({"author": author, "text": text})
    _save(data)
    return {"task_id": task_id, "comment_count": len(task["comments"])}


if __name__ == "__main__":
    mcp.run()
