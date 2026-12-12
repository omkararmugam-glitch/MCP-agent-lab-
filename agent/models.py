"""Model interface and an OpenAI-compatible chat-completions client.

The real client is stdlib-only (urllib): retry with backoff on 429/5xx, a per-run
token/cost budget, and a disk cache keyed on model+messages+tools+params.
No model name is hard-coded; everything comes from the environment.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent.trace import redact_text

CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache" / "llm"
Message = dict[str, Any]


class ModelError(RuntimeError):
    pass


class ConfigError(RuntimeError):
    pass


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] | None  # None if the model produced unparseable JSON
    raw: str


@dataclass
class ModelReply:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: float = 0.0
    latency_s: float = 0.0
    cached: bool = False
    prompt_hash: str = ""
    retries: int = 0  # HTTP attempts that failed (429/5xx/network) before this reply
    retry_reasons: list[str] = field(default_factory=list)


@dataclass
class Budget:
    max_tokens: int | None = 200_000
    max_cost: float | None = 1.0
    tokens: int = 0
    cost: float = 0.0

    def check(self) -> None:
        if self.max_tokens is not None and self.tokens >= self.max_tokens:
            raise BudgetExceeded(f"token budget exhausted ({self.tokens}/{self.max_tokens})")
        if self.max_cost is not None and self.cost >= self.max_cost:
            raise BudgetExceeded(f"cost budget exhausted (${self.cost:.4f}/${self.max_cost})")

    def charge(self, reply: ModelReply) -> None:
        if not reply.cached:  # cached replies cost nothing to replay
            self.tokens += reply.prompt_tokens + reply.completion_tokens
            self.cost += reply.cost


class Model(Protocol):
    name: str

    async def complete(self, messages: list[Message], tools: list[dict[str, Any]] | None) -> ModelReply: ...


# Bump when the prompt format changes, so replies cached under an older format are never replayed as new ones.
# 2: compact tool schemas, max_tokens 768 (2026-12-13).
CACHE_VERSION = 2


def prompt_hash(model: str, messages: list[Message], tools: list[dict[str, Any]] | None, params: dict[str, Any]) -> str:
    blob = json.dumps({"v": CACHE_VERSION, "model": model, "messages": messages, "tools": tools, "params": params},
                      sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def parse_tool_calls(raw_calls: list[dict[str, Any]] | None) -> list[ToolCall]:
    out = []
    for i, tc in enumerate(raw_calls or []):
        fn = tc.get("function", {})
        raw = fn.get("arguments") or "{}"
        try:
            args = json.loads(raw) if isinstance(raw, str) else raw
            if not isinstance(args, dict):
                args = None
        except json.JSONDecodeError:
            args = None
        out.append(ToolCall(id=tc.get("id") or f"call_{i}", name=fn.get("name", ""), arguments=args,
                            raw=raw if isinstance(raw, str) else json.dumps(raw)))
    return out


def rejected_tool_call(error_body: str) -> dict[str, Any] | None:
    """Some providers (Groq: 400 `tool_use_failed`) reject a reply that calls a tool not in the request,
    instead of returning it. Turn the rejected generation back into a normal tool-call response, so the
    agent loop reports "unknown tool" to the model as it does with any other provider.
    shortcut: the provider sends no usage for a rejected reply, so it is counted as 0 tokens; if this is
    frequent, estimate tokens from the prompt instead."""
    try:
        err = json.loads(error_body).get("error") or {}
        if err.get("code") != "tool_use_failed":
            return None
        gen = json.loads(err["failed_generation"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    gens = gen if isinstance(gen, list) else [gen]
    if not gens or not all(isinstance(g, dict) and isinstance(g.get("name"), str) for g in gens):
        return None
    calls = [{"id": f"call_rejected_{i}", "type": "function",
              "function": {"name": g["name"], "arguments": json.dumps(g.get("arguments") or g.get("parameters") or {})}}
             for i, g in enumerate(gens)]
    return {"choices": [{"message": {"content": "", "tool_calls": calls}}], "usage": {}}


class OpenAICompatModel:
    RETRY_STATUS = {429, 500, 502, 503, 504}

    def __init__(self, base_url: str, model: str, api_key: str, *, temperature: float = 0.0, max_tokens: int = 768,
                 seed: int | None = 0, price_in_per_mtok: float = 0.0, price_out_per_mtok: float = 0.0,
                 max_retries: int = 5, timeout_s: float = 60.0, cache_dir: Path | None = CACHE_DIR,
                 min_interval_s: float = 0.0, sleep: Callable[[float], None] = time.sleep) -> None:
        if not base_url or not model:
            raise ConfigError("LLM_BASE_URL and LLM_MODEL must be set")
        self.base_url = base_url.rstrip("/")
        self.name = model
        self._api_key = api_key
        self.params: dict[str, Any] = {"temperature": temperature, "max_tokens": max_tokens}
        if seed is not None:
            self.params["seed"] = seed
        self.price_in, self.price_out = price_in_per_mtok, price_out_per_mtok
        self.max_retries, self.timeout_s = max_retries, timeout_s
        self.cache_dir = cache_dir
        self.min_interval_s = min_interval_s  # pacing between HTTP calls, to stay under provider rate limits
        self._last_call = 0.0
        self._sleep = sleep

    @property
    def provider(self) -> str:
        """Host of the endpoint (no path, no credentials), for result headers."""
        return urllib.parse.urlsplit(self.base_url).hostname or "unknown"

    def cache_path(self, messages: list[Message], tools: list[dict[str, Any]] | None) -> Path | None:
        return self.cache_dir / f"{prompt_hash(self.name, messages, tools, self.params)}.json" if self.cache_dir else None

    @classmethod
    def from_env(cls, **overrides: Any) -> OpenAICompatModel:
        from agent.config import load_env

        load_env()
        key = os.environ.get("LLM_API_KEY", "")
        if not key:
            raise ConfigError("LLM_API_KEY is not set (put it in .env; see .env.example)")
        settings: dict[str, Any] = {
            "temperature": float(os.environ.get("LLM_TEMPERATURE", "0")),
            "price_in_per_mtok": float(os.environ.get("LLM_PRICE_IN_PER_MTOK", "0")),
            "price_out_per_mtok": float(os.environ.get("LLM_PRICE_OUT_PER_MTOK", "0")),
            "min_interval_s": float(os.environ.get("LLM_MIN_INTERVAL_S", "0")),
            "max_retries": int(os.environ.get("LLM_MAX_RETRIES", "5")),
        }
        return cls(os.environ.get("LLM_BASE_URL", ""), os.environ.get("LLM_MODEL", ""), key, **{**settings, **overrides})

    def __repr__(self) -> str:  # never show the key
        return f"OpenAICompatModel(base_url={self.base_url!r}, model={self.name!r})"

    async def complete(self, messages: list[Message], tools: list[dict[str, Any]] | None) -> ModelReply:
        return await asyncio.to_thread(self._complete_sync, messages, tools)

    def _complete_sync(self, messages: list[Message], tools: list[dict[str, Any]] | None) -> ModelReply:
        h = prompt_hash(self.name, messages, tools, self.params)
        cache_file = self.cache_dir / f"{h}.json" if self.cache_dir else None
        if cache_file and cache_file.exists():
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            reply = ModelReply(**{**data, "tool_calls": [ToolCall(**t) for t in data["tool_calls"]]})
            reply.cached, reply.latency_s, reply.retries, reply.retry_reasons = True, 0.0, 0, []
            return reply
        body: dict[str, Any] = {"model": self.name, "messages": messages, **self.params}
        if tools:
            body["tools"] = tools
        t0 = time.perf_counter()
        data, reasons = self._post(body)
        latency = time.perf_counter() - t0
        msg = (data.get("choices") or [{}])[0].get("message") or {}
        usage = data.get("usage") or {}
        pt, ct = int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
        reply = ModelReply(
            content=msg.get("content") or "", tool_calls=parse_tool_calls(msg.get("tool_calls")),
            prompt_tokens=pt, completion_tokens=ct,
            cost=(pt * self.price_in + ct * self.price_out) / 1_000_000, latency_s=latency, prompt_hash=h,
            retries=len(reasons), retry_reasons=reasons,
        )
        if cache_file:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(asdict(reply)), encoding="utf-8")
        return reply

    def _pace(self) -> None:
        wait = self._last_call + self.min_interval_s - time.monotonic()
        if wait > 0:
            self._sleep(wait)
        self._last_call = time.monotonic()

    def _post(self, body: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """POST with retry/backoff. Returns (response, reasons for each failed attempt)."""
        req_body = json.dumps(body).encode()
        last_err = ""
        reasons: list[str] = []
        for attempt in range(self.max_retries + 1):
            self._pace()
            req = urllib.request.Request(
                f"{self.base_url}/chat/completions", data=req_body, method="POST",
                # Cloudflare-fronted APIs (e.g. Groq) reject urllib's default User-Agent with 403 / error 1010.
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {self._api_key}",
                         "User-Agent": "mcp-agent-lab/1.0"},
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    result: dict[str, Any] = json.loads(resp.read().decode())
                    return result, reasons
            except urllib.error.HTTPError as e:
                raw_err = e.read().decode(errors="replace")
                rejected = rejected_tool_call(raw_err) if e.code == 400 else None
                if rejected is not None:
                    return rejected, reasons
                detail = redact_text(raw_err[:500])
                if e.code not in self.RETRY_STATUS:
                    raise ModelError(f"HTTP {e.code}: {detail}") from None
                last_err = f"HTTP {e.code}: {detail}"
                retry_after = e.headers.get("Retry-After") if e.headers else None
                delay = float(retry_after) if retry_after and retry_after.isdigit() else min(30.0, 0.5 * 2**attempt)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                last_err = f"{type(e).__name__}: {e}"
                delay = min(30.0, 0.5 * 2**attempt)
            reasons.append(last_err.split(":")[0])
            if attempt < self.max_retries:
                self._sleep(delay)
        raise ModelError(f"giving up after {self.max_retries + 1} attempts: {last_err}")


class BudgetedModel:
    """Wraps any model so every call is checked against and charged to a shared budget."""

    def __init__(self, inner: Model, budget: Budget) -> None:
        self.inner, self.budget, self.name = inner, budget, inner.name

    async def complete(self, messages: list[Message], tools: list[dict[str, Any]] | None) -> ModelReply:
        self.budget.check()
        reply = await self.inner.complete(messages, tools)
        self.budget.charge(reply)
        return reply
