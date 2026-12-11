"""Shared tool registration: annotations, auditing, error mapping."""

from __future__ import annotations

import functools
import logging
import sqlite3
from collections.abc import Callable
from typing import Any, TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from servers.sandbox import SandboxError, audit

F = TypeVar("F", bound=Callable[..., Any])

# Keep server stderr quiet; errors reach the client as tool errors anyway.
logging.getLogger("mcp").setLevel(logging.CRITICAL)


def register(server: MCPServer, server_name: str, *, destructive: bool) -> Callable[[F], F]:
    """Register `fn` as an MCP tool, audited, with destructive metadata.

    Expected failures (bad input, sandbox violations, SQL errors) become ToolError
    with a clear message; the raw function stays importable for unit tests.
    """

    def deco(fn: F) -> F:
        @functools.wraps(fn)
        def wrapper(**kwargs: Any) -> Any:
            try:
                result = fn(**kwargs)
            except (SandboxError, ValueError, TypeError, KeyError, sqlite3.Error, TimeoutError) as e:
                audit(server_name, fn.__name__, kwargs, ok=False, destructive=destructive, error=str(e))
                raise ToolError(f"{type(e).__name__}: {e}") from e
            audit(server_name, fn.__name__, kwargs, ok=True, destructive=destructive)
            return result

        server.tool(
            annotations=ToolAnnotations(
                read_only_hint=not destructive, destructive_hint=destructive, open_world_hint=False
            ),
            meta={"destructive": destructive},
        )(wrapper)
        return fn

    return deco
