"""Deterministic fault injection around any tool caller.

Wraps an async `call(name, args) -> (text, is_error)` function. Faults are
chosen by rules, not wall-clock randomness: a rule fires on the first `times`
calls of a tool (or on every call with `times=-1`), or with probability `prob`
drawn from an RNG seeded by (seed, tool, call index), so a rerun with the same
seed injects exactly the same faults.

Kinds: timeout, server_error (5xx-style), rate_limit (429), malformed (garbled
JSON returned as a *success*, the nastiest case), slow (real delay, then success).
"""

from __future__ import annotations

import asyncio
import hashlib
import random
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

ToolCaller = Callable[[str, dict[str, Any]], Awaitable[tuple[str, bool]]]
FaultKind = Literal["timeout", "server_error", "rate_limit", "malformed", "slow"]

MESSAGES: dict[str, str] = {
    "timeout": "TimeoutError: tool call timed out after 10s",
    "server_error": "ServerError: 503 Service Unavailable (upstream temporarily failing)",
    "rate_limit": "RateLimitError: 429 Too Many Requests, retry after 1s",
}


@dataclass(frozen=True)
class Fault:
    tool: str  # exposed tool name, e.g. "db__query_readonly", or "*"
    kind: FaultKind
    times: int = 1  # fail the first N calls; -1 = every call
    prob: float | None = None  # if set, fail each call with this probability instead
    delay_s: float = 0.2  # for kind=slow


class FlakyCaller:
    def __init__(self, inner: ToolCaller, faults: list[Fault], seed: int = 0) -> None:
        self.inner = inner
        self.faults = faults
        self.seed = seed
        self.calls: Counter[str] = Counter()
        self.injected: list[dict[str, Any]] = []

    def _fires(self, f: Fault, name: str, idx: int) -> bool:
        if f.tool not in ("*", name):
            return False
        if f.prob is not None:
            h = int(hashlib.sha256(f"{self.seed}:{name}:{idx}".encode()).hexdigest()[:8], 16)
            return random.Random(h).random() < f.prob
        return f.times < 0 or idx < f.times

    async def __call__(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        idx = self.calls[name]
        self.calls[name] += 1
        for f in self.faults:
            if not self._fires(f, name, idx):
                continue
            self.injected.append({"tool": name, "call_index": idx, "kind": f.kind})
            if f.kind == "slow":
                await asyncio.sleep(f.delay_s)
                return await self.inner(name, args)
            if f.kind == "malformed":
                text, is_error = await self.inner(name, args)
                return (text[: max(1, len(text) // 3)] + '\x00{"', False) if not is_error else (text, is_error)
            if f.kind == "timeout":
                raise TimeoutError(MESSAGES["timeout"])
            return MESSAGES[f.kind], True
        return await self.inner(name, args)
