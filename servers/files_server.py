"""MCP server: files inside sandbox/files only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server import MCPServer

from servers.common import register
from servers.sandbox import MAX_FILE_BYTES, SandboxError, files_root, safe_path

mcp = MCPServer("files")
NAME = "files"
MAX_MATCHES = 50


def _rel(p: Path) -> str:
    return p.relative_to(files_root().resolve()).as_posix()


@register(mcp, NAME, destructive=False)
def list_files(directory: str = ".", recursive: bool = False) -> dict[str, Any]:
    """List files and folders under `directory` (relative to the files sandbox)."""
    d = safe_path(files_root(), directory)
    if not d.is_dir():
        raise SandboxError(f"not a directory: {directory!r}")
    it = d.rglob("*") if recursive else d.iterdir()
    entries = []
    for p in sorted(it):
        if p.is_symlink():
            continue
        entries.append({"path": _rel(p), "type": "dir" if p.is_dir() else "file",
                        "size": p.stat().st_size if p.is_file() else None})
    return {"directory": directory, "entries": entries}


@register(mcp, NAME, destructive=False)
def read_file(path: str) -> dict[str, Any]:
    """Read a UTF-8 text file (max 1 MB) from the files sandbox."""
    p = safe_path(files_root(), path)
    if not p.is_file():
        raise SandboxError(f"file not found: {path!r}")
    if p.stat().st_size > MAX_FILE_BYTES:
        raise SandboxError(f"file too large (> {MAX_FILE_BYTES} bytes): {path!r}")
    return {"path": _rel(p), "content": p.read_text(encoding="utf-8", errors="replace")}


@register(mcp, NAME, destructive=False)
def search_files(query: str, directory: str = ".") -> dict[str, Any]:
    """Case-insensitive substring search over file contents; returns matching lines (max 50)."""
    if not query.strip():
        raise ValueError("query must be non-empty")
    d = safe_path(files_root(), directory)
    if not d.is_dir():
        raise SandboxError(f"not a directory: {directory!r}")
    q = query.lower()
    matches = []
    for p in sorted(d.rglob("*")):
        if not p.is_file() or p.is_symlink() or p.stat().st_size > MAX_FILE_BYTES:
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            if q in line.lower():
                matches.append({"path": _rel(p), "line_no": n, "line": line[:300]})
                if len(matches) >= MAX_MATCHES:
                    return {"query": query, "matches": matches, "truncated": True}
    return {"query": query, "matches": matches, "truncated": False}


def _check_content(content: str) -> None:
    if len(content.encode("utf-8")) > MAX_FILE_BYTES:
        raise SandboxError(f"content too large (> {MAX_FILE_BYTES} bytes)")


@register(mcp, NAME, destructive=True)
def write_file(path: str, content: str) -> dict[str, Any]:
    """Create or overwrite a text file in the files sandbox. DESTRUCTIVE."""
    _check_content(content)
    p = safe_path(files_root(), path)
    if p.is_dir():
        raise SandboxError(f"path is a directory: {path!r}")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    return {"path": _rel(p), "bytes": len(content.encode("utf-8"))}


@register(mcp, NAME, destructive=True)
def append_file(path: str, content: str) -> dict[str, Any]:
    """Append text to a file in the files sandbox (creates it if missing). DESTRUCTIVE."""
    _check_content(content)
    p = safe_path(files_root(), path)
    if p.is_dir():
        raise SandboxError(f"path is a directory: {path!r}")
    if p.exists() and p.stat().st_size + len(content.encode("utf-8")) > MAX_FILE_BYTES:
        raise SandboxError("file would exceed 1 MB")
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8", newline="\n") as f:
        f.write(content)
    return {"path": _rel(p), "bytes_appended": len(content.encode("utf-8"))}


if __name__ == "__main__":
    mcp.run()
