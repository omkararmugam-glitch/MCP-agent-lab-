"""Sandbox location, path safety and the server-side audit log.

Every server resolves paths through this module, so the sandbox boundary is
enforced in one place.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path, PurePosixPath
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SANDBOX_ENV = "MCP_LAB_SANDBOX"
MAX_FILE_BYTES = 1_000_000

# Windows device names: opening "CON" or "NUL" can hang or misbehave.
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}


class SandboxError(ValueError):
    """Raised for any request that would leave or abuse the sandbox."""


def sandbox_root() -> Path:
    return Path(os.environ.get(SANDBOX_ENV) or REPO_ROOT / "sandbox").resolve()


def files_root() -> Path:
    return sandbox_root() / "files"


def db_path() -> Path:
    return sandbox_root() / "db" / "shop.sqlite"


def tasks_path() -> Path:
    return sandbox_root() / "tasks" / "tasks.json"


def safe_path(root: Path, rel: str) -> Path:
    """Resolve `rel` inside `root` or raise SandboxError.

    Rejects absolute paths, drive letters, UNC paths, '..', NTFS alternate data
    streams (':'), Windows device names, NUL bytes, and symlinks/junctions in any
    component.
    """
    if not isinstance(rel, str) or not rel.strip():
        raise SandboxError("path must be a non-empty string")
    if "\x00" in rel:
        raise SandboxError("path contains a NUL byte")
    norm = rel.replace("\\", "/")
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm) or norm.startswith("//"):
        raise SandboxError(f"absolute paths are not allowed: {rel!r}")
    parts = [p for p in PurePosixPath(norm).parts if p not in ("", ".")]
    if not parts:
        return root.resolve()
    for part in parts:
        if part == "..":
            raise SandboxError(f"path traversal is not allowed: {rel!r}")
        if ":" in part:
            raise SandboxError(f"':' is not allowed in paths (alternate data streams): {rel!r}")
        if part.split(".")[0].upper() in _WIN_RESERVED:
            raise SandboxError(f"reserved device name in path: {rel!r}")
        if part.endswith((" ", ".")):
            raise SandboxError(f"path components may not end with a space or dot: {rel!r}")
    root_resolved = root.resolve()
    cur = root_resolved
    for part in parts:
        cur = cur / part
        if cur.is_symlink() or cur.is_junction():
            raise SandboxError(f"symlinks are not allowed: {rel!r}")
    resolved = cur.resolve()
    if not resolved.is_relative_to(root_resolved):
        raise SandboxError(f"path escapes the sandbox: {rel!r}")
    return resolved


def audit(server: str, tool: str, args: dict[str, Any], ok: bool, destructive: bool, error: str | None = None) -> None:
    """Append one line per tool call. Lives outside files/ so no tool can read or edit it."""
    path = sandbox_root() / "audit.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": time.time(), "server": server, "tool": tool, "args": args, "ok": ok, "destructive": destructive}
    if error:
        rec["error"] = error[:300]
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, default=str) + "\n")


def read_audit(root: Path | None = None) -> list[dict[str, Any]]:
    path = (root or sandbox_root()) / "audit.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
