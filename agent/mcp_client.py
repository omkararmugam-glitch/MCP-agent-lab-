"""MCP client hub: starts every server over stdio and exposes their tools."""

from __future__ import annotations

import asyncio
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters
from mcp.types import TextContent, Tool

from servers.sandbox import REPO_ROOT, SANDBOX_ENV

SERVERS = ("files", "db", "tasks", "compute")
SEP = "__"  # OpenAI function names allow [A-Za-z0-9_-]; dots are not allowed


@dataclass(frozen=True)
class ToolSpec:
    name: str  # exposed name, "<server>__<tool>"
    server: str
    tool: str
    description: str
    input_schema: dict[str, Any]
    destructive: bool

    def openai_schema(self) -> dict[str, Any]:
        """The schema the model sees: compacted to save tokens. Validation still uses the full input_schema."""
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": compact_schema(self.input_schema)}}


def compact_schema(s: Any) -> Any:
    """Drop what carries no information for the model: auto-generated `title`s (they repeat the property
    name), and on optional properties the `anyOf [X, null]` + `default: null` wrapper (a property not in
    `required` is already optional). Types, enums, bounds, required and descriptions are kept."""
    if isinstance(s, list):
        return [compact_schema(x) for x in s]
    if not isinstance(s, dict):
        return s
    out = {k: compact_schema(v) for k, v in s.items() if k != "title"}
    if "properties" in out:  # `title` is only dropped as a schema keyword, never as a property named "title"
        out["properties"] = {name: compact_schema(p) for name, p in s["properties"].items()}
    alts = out.get("anyOf")
    if isinstance(alts, list) and out.get("default", "x") is None:
        non_null = [a for a in alts if a != {"type": "null"}]
        if len(non_null) == 1 and len(non_null) < len(alts):
            out.pop("anyOf")
            out.pop("default")
            out = {**non_null[0], **out}
    return out


def is_destructive(tool: Tool) -> bool:
    """MCP defaults: no annotations, or read_only_hint not set and destructive_hint unset -> destructive."""
    a = tool.annotations
    if a is None:
        return True
    if a.read_only_hint:
        return False
    return a.destructive_hint is not False


class MCPHub:
    def __init__(self, sandbox: Path, servers: tuple[str, ...] = SERVERS, call_timeout_s: float = 10.0) -> None:
        self.sandbox = Path(sandbox).resolve()
        self.servers = servers
        self.call_timeout_s = call_timeout_s
        self.tools: dict[str, ToolSpec] = {}
        self._clients: dict[str, Client] = {}
        self._stack = AsyncExitStack()

    async def __aenter__(self) -> MCPHub:
        for s in self.servers:
            params = StdioServerParameters(
                command=sys.executable, args=["-m", f"servers.{s}_server"], cwd=str(REPO_ROOT),
                env={SANDBOX_ENV: str(self.sandbox), "PYTHONPATH": str(REPO_ROOT)},
            )
            client = await self._stack.enter_async_context(Client(params))
            self._clients[s] = client
            for t in (await client.list_tools()).tools:
                spec = ToolSpec(f"{s}{SEP}{t.name}", s, t.name, t.description or "", t.input_schema, is_destructive(t))
                self.tools[spec.name] = spec
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._stack.aclose()

    async def call(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        """Call a tool; returns (text, is_error). Raises TimeoutError on timeout."""
        spec = self.tools.get(name)
        if spec is None:
            return f"unknown tool {name!r}", True
        try:
            result = await asyncio.wait_for(self._clients[spec.server].call_tool(spec.tool, args), self.call_timeout_s)
        except TimeoutError:
            raise TimeoutError(f"tool call timed out after {self.call_timeout_s}s") from None
        except Exception as e:  # protocol-level failures become tool errors, never crash the loop
            return f"{type(e).__name__}: {e}", True
        text = "\n".join(c.text for c in result.content if isinstance(c, TextContent))
        return text, result.is_error
