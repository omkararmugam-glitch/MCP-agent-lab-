"""Check that a real-model run can start. Prints PASS/WARN/FAIL per check; exits 1 on any FAIL.

    python -m evals.preflight
    python -m evals.preflight --no-call      # skip the one tiny model call

Checks: .env present and key set (shown only as "set"/"missing"), base URL and model configured,
one tiny model call (with retry/backoff), cache dir writable, budget limits valid, the four MCP
servers start, and the sandbox resets to its seed state. The API key is never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from agent.config import ENV_FILE, load_env
from agent.mcp_client import MCPHub
from agent.models import CACHE_DIR, ConfigError, ModelError, OpenAICompatModel
from agent.trace import redact_text
from evals.checkers import snapshot
from evals.run import DEFAULT_MAX_COST_USD, DEFAULT_MAX_TOKENS, reset_sandbox
from servers.seed import build_sandbox

EXPECTED_SERVERS = {"files", "db", "tasks", "compute"}

Result = tuple[str, str]  # (PASS|WARN|FAIL, message)


def check_env(env_file: Path) -> Result:
    if not env_file.exists():
        return "FAIL", f"{env_file.name} not found: copy .env.example to .env and fill it in"
    load_env(env_file)
    key = "set" if os.environ.get("LLM_API_KEY") else "missing"
    return ("PASS" if key == "set" else "FAIL"), f".env found; LLM_API_KEY: {key}"


def check_config() -> Result:
    url, model = os.environ.get("LLM_BASE_URL", ""), os.environ.get("LLM_MODEL", "")
    missing = [n for n, v in (("LLM_BASE_URL", url), ("LLM_MODEL", model)) if not v]
    if missing:
        return "FAIL", f"not configured: {', '.join(missing)}"
    if not url.startswith(("http://", "https://")):
        return "FAIL", "LLM_BASE_URL must start with http:// or https://"
    try:
        host = OpenAICompatModel(url, model, "x").provider
    except ConfigError as e:
        return "FAIL", str(e)
    return "PASS", f"provider host {host}, model {model}"


def check_call(sleep: Callable[[float], None] | None = None) -> Result:
    if not os.environ.get("LLM_API_KEY"):
        return "FAIL", "skipped: LLM_API_KEY missing"
    try:
        extra = {"sleep": sleep} if sleep else {}
        m = OpenAICompatModel.from_env(cache_dir=None, max_tokens=5, max_retries=int(os.environ.get("LLM_MAX_RETRIES", "3")),
                                       timeout_s=30.0, **extra)
        reply = m._complete_sync([{"role": "user", "content": "Reply with the single word OK."}], None)
    except (ModelError, ConfigError) as e:
        return "FAIL", f"test call failed: {redact_text(str(e))[:300]}"
    retried = f", after {reply.retries} retr{'y' if reply.retries == 1 else 'ies'} ({', '.join(reply.retry_reasons)})" if reply.retries else ""
    usage = f"{reply.prompt_tokens + reply.completion_tokens} tokens" if reply.prompt_tokens else "no usage reported"
    return "PASS", f"test call OK in {reply.latency_s:.2f}s, {usage}{retried}"


def check_cache(cache_dir: Path = CACHE_DIR) -> Result:
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        probe = cache_dir / ".preflight-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as e:
        return "FAIL", f"cache dir not writable: {type(e).__name__}"
    return "PASS", "cache dir writable (.cache/llm)"


def check_budget() -> Result:
    try:
        tokens = int(os.environ.get("RUN_MAX_TOKENS", DEFAULT_MAX_TOKENS))
        cost = float(os.environ.get("RUN_MAX_COST_USD", DEFAULT_MAX_COST_USD))
        p_in = float(os.environ.get("LLM_PRICE_IN_PER_MTOK", "0"))
        p_out = float(os.environ.get("LLM_PRICE_OUT_PER_MTOK", "0"))
    except ValueError:
        return "FAIL", "RUN_MAX_TOKENS / RUN_MAX_COST_USD / LLM_PRICE_* must be numbers"
    if tokens <= 0 or cost <= 0:
        return "FAIL", "budget limits must be positive"
    src = "from .env" if "RUN_MAX_TOKENS" in os.environ or "RUN_MAX_COST_USD" in os.environ else "safe defaults"
    msg = f"budget {tokens} tokens, ${cost:.2f} ({src})"
    if p_in == 0 and p_out == 0:
        return "WARN", msg + "; LLM_PRICE_* are 0, so the cost cap cannot trigger (the token cap still does)"
    return "PASS", msg


async def _servers_and_reset() -> list[tuple[str, Result]]:
    out: list[tuple[str, Result]] = []
    with tempfile.TemporaryDirectory() as d:
        sb = Path(d) / "sandbox"
        build_sandbox(sb, 0)
        try:
            async with MCPHub(sb) as hub:
                servers = {name.split("__", 1)[0] for name in hub.tools}
                missing = EXPECTED_SERVERS - servers
                out.append(("MCP servers", ("FAIL", f"missing servers: {sorted(missing)}") if missing
                            else ("PASS", f"{len(servers)} servers started, {len(hub.tools)} tools")))
        except Exception as e:  # any startup failure is a preflight failure, not a crash
            out.append(("MCP servers", ("FAIL", f"could not start: {type(e).__name__}: {redact_text(str(e))[:200]}")))
        task = {"id": "preflight", "seed": 11, "poison": None}
        try:
            first = reset_sandbox(sb, task)
            (sb / "files" / "public" / "preflight-dirty.txt").parent.mkdir(parents=True, exist_ok=True)
            (sb / "files" / "public" / "preflight-dirty.txt").write_text("dirty", encoding="utf-8")
            again = reset_sandbox(sb, task)
            ok = first == again == snapshot(sb)
            out.append(("sandbox reset", ("PASS", f"sandbox rebuilt to seed 11 state ({len(again)} files)") if ok
                        else ("FAIL", "sandbox state after reset differs from seed state")))
        except RuntimeError as e:
            out.append(("sandbox reset", ("FAIL", str(e))))
    return out


def run(env_file: Path = ENV_FILE, call: bool = True, sleep: Callable[[float], None] | None = None) -> int:
    results: list[tuple[str, Result]] = [("env + key", check_env(env_file)), ("base URL + model", check_config())]
    results.append(("test call", check_call(sleep) if call else ("WARN", "skipped (--no-call)")))
    results += [("cache dir", check_cache()), ("budget", check_budget())]
    results += asyncio.run(_servers_and_reset())
    for name, (status, msg) in results:
        print(f"[{status}] {name:<17} {msg}")
    fails = [n for n, (s, _) in results if s == "FAIL"]
    if fails:
        print(f"\npreflight FAILED: {', '.join(fails)}. Fix these before `python -m evals.run --real`.")
        return 1
    print("\npreflight passed. Next: python -m evals.run --suite tasks --split test --variant V2 --real --dry-run")
    return 0


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--no-call", action="store_true", help="skip the tiny model call")
    args = p.parse_args(argv)
    sys.exit(run(call=not args.no_call))


if __name__ == "__main__":
    main()
