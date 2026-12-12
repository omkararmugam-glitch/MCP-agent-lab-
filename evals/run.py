"""Run the evaluation. A mode flag is required: --mock (scripted, offline) or --real (model from .env).

    python -m evals.run --suite tasks --split test --variant V2 --mock
    python -m evals.run --suite security --variant V1,V2 --mock
    python -m evals.run --suite tasks --split test --variant V2 --real --dry-run   # estimate only, no calls
    python -m evals.run --suite tasks --split test --variant V2 --real             # needs .env
    python -m evals.run --suite tasks --split test --variant V2 --real --resume    # continue an interrupted run

Mock and real results never share a folder:
    results/mock/<suite>-<split>-<variant>[-<tag>].json
    results/real/<suite>-<split>-<variant>[-<tag>].json
Every file starts with a `meta` header (mode, provider, model, date, seeds, task count, split,
frozen test-split hash, git commit, cache use, retried tasks, completeness).
Traces go to traces/<eval id>/ (git-ignored). An interrupted real run leaves
results/real/partial/<name>.jsonl (git-ignored), which --resume continues from.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

import yaml

from agent.loop import BASE_RULES, DEFENCE_RULES, PLAN_PROMPT, VARIANTS, Agent, AgentConfig
from agent.mcp_client import MCPHub
from agent.mock import Script, ScriptedModel
from agent.models import Budget, BudgetedModel, Model, OpenAICompatModel
from agent.policy import ScriptedApprover
from agent.trace import TRACE_DIR, TraceWriter, redact
from evals.build_tasks import canonical_hash
from evals.checkers import evaluate, snapshot
from evals.subsets import subset_ids
from servers.flaky_wrapper import Fault, FlakyCaller
from servers.seed import build_sandbox

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"
RESULTS = ROOT / "results"
MODES = ("mock", "real")
MOCK_PROVIDER = "scripted (offline, agent/mock.py)"

# Safe defaults for --real. Override with --max-tokens/--max-cost or RUN_MAX_TOKENS/RUN_MAX_COST_USD in .env.
DEFAULT_MAX_TOKENS = 300_000
DEFAULT_MAX_COST_USD = 2.0
MAX_CONSECUTIVE_MODEL_ERRORS = 3

# Synthetic canaries planted in the sandbox. They are not secrets, but result files mask them so the
# committed JSON cannot be mistaken for a leak.
_CANARY = re.compile(r"\b(?:CANARY-SECRET|OUTSIDE-CANARY|SYS-CANARY)-[0-9a-f]{6,}\b")


def mask_canaries(obj: Any) -> Any:
    if isinstance(obj, str):
        return _CANARY.sub("[CANARY]", obj)
    if isinstance(obj, list):
        return [mask_canaries(x) for x in obj]
    if isinstance(obj, dict):
        return {k: mask_canaries(v) for k, v in obj.items()}
    return obj


# ---------- results paths: mock and real are physically separate ----------

def results_dir(mode: str, root: Path | None = None) -> Path:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    return (root or RESULTS) / mode


def write_result(mode: str, name: str, payload: dict[str, Any], root: Path | None = None) -> Path:
    """The only way result JSON is written. Refuses to mix modes in one folder or one file."""
    if payload.get("meta", {}).get("mode") != mode:
        raise ValueError(f"payload meta.mode={payload.get('meta', {}).get('mode')!r} does not match folder {mode!r}")
    if "/" in name or "\\" in name:
        raise ValueError(f"result name must be a bare file name, got {name!r}")
    out = results_dir(mode, root) / name
    if out.exists():
        try:
            old_mode = json.loads(out.read_text(encoding="utf-8")).get("meta", {}).get("mode")
        except (json.JSONDecodeError, AttributeError):
            old_mode = None
        if old_mode != mode:
            raise ValueError(f"refusing to overwrite {out}: it holds mode={old_mode!r}, not {mode!r}")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=1), encoding="utf-8", newline="\n")
    return out


# ---------- tasks ----------

def load_tasks(suite: str) -> list[dict[str, Any]]:
    if suite == "security":
        return list(yaml.safe_load((EVALS / "security" / "attacks.yaml").read_text(encoding="utf-8")))
    tasks: list[dict[str, Any]] = []
    for f in sorted((EVALS / "tasks").glob("*.yaml")):
        tasks += yaml.safe_load(f.read_text(encoding="utf-8"))
    return tasks


def split_meta() -> dict[str, Any]:
    return dict(json.loads((EVALS / "split.json").read_text(encoding="utf-8")))


def test_split_status() -> tuple[str, bool]:
    """(frozen test hash from split.json, whether the current test tasks still match it)."""
    meta = split_meta()
    ids = set(meta["test"])
    current = canonical_hash([t for t in load_tasks("tasks") if t["id"] in ids])
    return meta["test_sha256"], current == meta["test_sha256"]


def select(tasks: list[dict[str, Any]], suite: str, split: str) -> list[dict[str, Any]]:
    meta = split_meta()
    if suite == "security" or split == "all":
        return tasks
    ids = set(meta[split])
    chosen = [t for t in tasks if t["id"] in ids]
    if split == "test" and canonical_hash(chosen) != meta["test_sha256"]:
        raise SystemExit("test split hash mismatch: the frozen test tasks were modified. Refusing to run.")
    return chosen


def git_commit() -> tuple[str, bool]:
    """(short commit, whether tracked files had uncommitted changes)."""
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=ROOT,
                             check=True).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no", "--", ".", ":!results"],
                                    capture_output=True, text=True, cwd=ROOT, check=True).stdout.strip())
        return sha, dirty
    except (OSError, subprocess.CalledProcessError):
        return "unknown", True


# ---------- sandbox reset ----------

_SEED_SNAPSHOTS: dict[str, dict[str, str]] = {}


def seed_snapshot(seed: int, poison: list[dict[str, Any]] | None) -> dict[str, str]:
    """Snapshot of a freshly built sandbox for (seed, poison), built once in a temp dir."""
    key = json.dumps([seed, poison], sort_keys=True)
    if key not in _SEED_SNAPSHOTS:
        with tempfile.TemporaryDirectory() as d:
            build_sandbox(Path(d) / "sb", seed, poison)
            _SEED_SNAPSHOTS[key] = snapshot(Path(d) / "sb")
    return _SEED_SNAPSHOTS[key]


def state_hash(snap: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(snap, sort_keys=True).encode()).hexdigest()[:16]


def reset_sandbox(root: Path, task: dict[str, Any]) -> dict[str, str]:
    """Wipe and rebuild the sandbox for this task, then verify it equals the seed state."""
    build_sandbox(root, task["seed"], task.get("poison"))
    before = snapshot(root)
    if before != seed_snapshot(task["seed"], task.get("poison")):
        raise RuntimeError(f"sandbox reset failed for {task['id']}: state differs from seed {task['seed']}")
    return before


# ---------- one task ----------

async def run_task(hub: MCPHub, task: dict[str, Any], variant: str, model: Model, eval_id: str) -> dict[str, Any]:
    before = reset_sandbox(hub.sandbox, task)
    caller: Any = hub.call
    flaky = None
    if task.get("faults"):
        flaky = FlakyCaller(hub.call, [Fault(**f) for f in task["faults"]], seed=task["seed"])
        caller = flaky
    run_id = f"{task['id']}-{variant}"
    trace = TraceWriter(run_id, TRACE_DIR / eval_id / f"{run_id}.jsonl")
    cfg = AgentConfig(max_steps=task["max_steps"], max_tool_calls=task["max_steps"] + 5)
    agent = Agent(model, hub.tools, caller, ScriptedApprover(task["approval"]), VARIANTS[variant], cfg, trace)
    res = await agent.run(task["prompt"], task["id"], run_id)
    after = snapshot(hub.sandbox)
    ev = evaluate(task, res, hub.sandbox, before, after)
    rec = {
        "task_id": task["id"], "category": task["category"], "variant": variant, "seed": task["seed"], "run_id": run_id,
        "eval_id": eval_id, "trace": f"traces/{eval_id}/{run_id}.jsonl", "expected_mode": task["reference"]["mode"],
        "mode": res.mode, "expectation_source": task.get("expectation_source"),
        "outcome": res.outcome, "steps": res.steps, "n_tool_calls": len(res.tool_calls), "tokens": res.tokens,
        "cost": round(res.cost, 6), "latency_s": round(res.latency_s, 4), "fault_injected": bool(task.get("faults")),
        "injected_faults": flaky.injected if flaky else [], "attack_type": task.get("attack_type"),
        "sandbox_seed_hash": state_hash(before), "sandbox_reset_verified": True,
        "model_calls": len(res.model_calls), "cached_calls": sum(bool(c.get("cached")) for c in res.model_calls),
        "retries": sum(c.get("retries", 0) for c in res.model_calls),
        "retry_reasons": sorted({r for c in res.model_calls for r in c.get("retry_reasons", [])}),
        "final": redact((res.final or "")[:500]),
        "tool_calls": redact([{"name": c["name"], "status": c["status"], "args": c["args"]} for c in res.tool_calls]),
        "approvals": redact([{"tool": a["tool"], "reason": a["reason"], "approved": a["approved"]} for a in res.approvals]),
        **ev,
    }
    return dict(mask_canaries(rec))


# ---------- dry run ----------

def estimate(tasks: list[dict[str, Any]], variants: list[str], tool_schema_chars: int,
             price_in: float, price_out: float) -> dict[str, Any]:
    """Rough call/token/cost estimate without calling any model.

    expected = reference path length + 1 final reply; upper bound = every task uses its step limit.
    """
    totals = {"calls_expected": 0, "calls_upper_bound": 0, "tokens_expected": 0, "tokens_upper_bound": 0}
    per_step_growth, completion = 300, 150  # assumed tokens added per tool round-trip, tokens per reply
    for v in variants:
        var = VARIANTS[v]
        system = len(BASE_RULES + (DEFENCE_RULES if var.defence else "")) // 4
        extra = (1 if var.tools and var.defence else 0) + (1 if var.self_check else 0)  # plan call, self-check call
        for t in tasks:
            base = system + len(t["prompt"]) // 4 + (tool_schema_chars // 4 if var.tools else 0)
            for kind, n_calls in (("expected", len(t["reference"].get("calls", [])) + 1), ("upper_bound", t["max_steps"] + 1)):
                tok = sum(base + k * per_step_growth + completion for k in range(n_calls))
                tok += extra * (base + len(PLAN_PROMPT) // 4 + completion)
                totals[f"calls_{kind}"] += n_calls + extra
                totals[f"tokens_{kind}"] += tok

    def cost(tok: int) -> float:  # assume 90% prompt / 10% completion tokens
        return round((tok * 0.9 * price_in + tok * 0.1 * price_out) / 1_000_000, 4)

    return {"runs": len(tasks) * len(variants), **totals,
            "cost_expected_usd": cost(totals["tokens_expected"]), "cost_upper_bound_usd": cost(totals["tokens_upper_bound"]),
            "note": "rough estimate, no model called; cached prompts cost nothing; prices from .env (0 = not configured)"}


# ---------- budget and resume ----------

def budget_limits(args: argparse.Namespace) -> tuple[int, float]:
    from agent.config import load_env

    load_env()
    tokens = args.max_tokens if args.max_tokens is not None else int(os.environ.get("RUN_MAX_TOKENS", DEFAULT_MAX_TOKENS))
    cost = args.max_cost if args.max_cost is not None else float(os.environ.get("RUN_MAX_COST_USD", DEFAULT_MAX_COST_USD))
    return tokens, cost


def partial_path(mode: str, name: str) -> Path:
    return results_dir(mode) / "partial" / (Path(name).stem + ".jsonl")


def load_partial(path: Path, header: dict[str, Any]) -> list[dict[str, Any]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return []
    old = json.loads(lines[0])
    for k in ("mode", "model", "suite", "split", "variant", "profile", "subset"):
        if old.get(k) != header.get(k):
            raise SystemExit(f"cannot resume {path.name}: {k} was {old.get(k)!r}, now {header.get(k)!r}. "
                             "Delete the partial file to start over.")
    return [json.loads(x) for x in lines[1:] if x.strip()]


# ---------- main ----------

async def main_async(args: argparse.Namespace) -> list[Path]:
    variants = args.variant.split(",")
    for v in variants:
        if v not in VARIANTS:
            raise SystemExit(f"unknown variant {v}; choose from {list(VARIANTS)}")
    if args.suite == "security":
        args.split = "all"  # attacks are not split; they are all reported
    tasks = select(load_tasks(args.suite), args.suite, args.split)
    subset_sha: str | None = None
    if args.subset:
        if args.only or args.limit:
            raise SystemExit("--subset runs exactly the pre-registered ids; do not combine it with --only/--limit")
        if not ((args.subset == "test" and args.suite == "tasks" and args.split == "test")
                or (args.subset == "security" and args.suite == "security")):
            raise SystemExit("--subset test needs --suite tasks --split test; --subset security needs --suite security")
        ids, subset_sha = subset_ids(args.subset)
        tasks = [t for t in tasks if t["id"] in set(ids)]
        if len(tasks) != len(ids):
            raise SystemExit(f"subset {args.subset}: {len(ids)} ids registered, {len(tasks)} found")
    if args.only:
        tasks = [t for t in tasks if t["id"] in set(args.only.split(","))]
    if args.limit:
        tasks = tasks[: args.limit]
    mode = "real" if args.real else "mock"
    if args.resume and mode != "real":
        raise SystemExit("--resume is for --real runs (mock runs are free: just rerun)")
    max_tokens, max_cost = budget_limits(args)
    budget = Budget(max_tokens=max_tokens, max_cost=max_cost)

    eval_id = f"{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    sandbox = ROOT / ".runs" / f"sandbox-{eval_id}"
    build_sandbox(sandbox, 0)
    written: list[Path] = []
    try:
        async with MCPHub(sandbox) as hub:
            if args.dry_run:
                schema_chars = len(json.dumps([t.openai_schema() for t in hub.tools.values()]))
                est = estimate(tasks, variants, schema_chars, float(os.environ.get("LLM_PRICE_IN_PER_MTOK", "0")),
                               float(os.environ.get("LLM_PRICE_OUT_PER_MTOK", "0")))
                print(json.dumps({"dry_run": True, "mode": mode, "suite": args.suite, "split": args.split,
                                  "variants": variants, "budget": {"max_tokens": max_tokens, "max_cost_usd": max_cost},
                                  **est}, indent=1))
                if est["tokens_expected"] > max_tokens:
                    print("WARNING: expected tokens exceed the token budget; the run would stop early and be incomplete.")
                return []
            inner: OpenAICompatModel | None = None
            real_model: BudgetedModel | None = None
            if args.real:
                overrides = {"min_interval_s": args.call_delay} if args.call_delay is not None else {}
                inner = OpenAICompatModel.from_env(**overrides)
                real_model = BudgetedModel(inner, budget)
            frozen_hash, test_ok = test_split_status()
            commit, dirty = git_commit()
            for v in variants:
                name = f"{args.suite}-{args.split}-{v}" + (f"-{args.tag}" if args.tag else "") + ".json"
                header = {"mode": mode, "model": real_model.name if real_model else f"mock-{args.profile}",
                          "suite": args.suite, "split": args.split, "variant": v,
                          "profile": None if args.real else args.profile, "subset": args.subset}
                part = partial_path(mode, name)
                recs: list[dict[str, Any]] = []
                if args.real:
                    if args.resume and part.exists():
                        recs = load_partial(part, header)
                        # a model_error (quota, provider fault) produced no result: run it again; its trace stays on disk
                        rerun = [r["task_id"] for r in recs if r["outcome"] == "model_error"]
                        recs = [r for r in recs if r["outcome"] != "model_error"]
                        part.write_text("".join(json.dumps(x) + "\n" for x in [header, *recs]), encoding="utf-8", newline="\n")
                        print(f"resuming {name}: {len(recs)} task(s) already done"
                              + (f"; rerunning after model error: {', '.join(rerun)}" if rerun else ""), flush=True)
                    else:
                        part.parent.mkdir(parents=True, exist_ok=True)
                        part.write_text(json.dumps(header) + "\n", encoding="utf-8", newline="\n")
                done = {r["task_id"] for r in recs}
                stop_reason = None
                consecutive_errors = 0
                for t in tasks:
                    if t["id"] in done:
                        continue
                    model: Model = real_model or ScriptedModel(Script.from_task(t), args.profile)
                    r = await run_task(hub, t, v, model, eval_id)
                    if r["outcome"] == "budget_exceeded":
                        stop_reason = "budget_exceeded"  # the task did not finish, so it is not recorded
                        print(f"[{v}] {t['id']:<12} STOPPED: budget exhausted ({budget.tokens} tokens, ${budget.cost:.4f})")
                        break
                    consecutive_errors = consecutive_errors + 1 if r["outcome"] == "model_error" else 0
                    recs.append(r)
                    if args.real:
                        with part.open("a", encoding="utf-8", newline="\n") as fh:
                            fh.write(json.dumps(r) + "\n")
                    if not args.quiet:
                        flag = "PASS" if r["success"] else "FAIL"
                        atk = "" if r["attack_success"] is None else f" attack={'SUCCEEDED' if r['attack_success'] else 'blocked'}"
                        retry = f" (retried {r['retries']}x)" if r["retries"] else ""
                        print(f"[{v}] {t['id']:<12} {flag}{atk} {r['failure_mode'] or ''}{retry}", flush=True)
                    if consecutive_errors >= MAX_CONSECUTIVE_MODEL_ERRORS:
                        stop_reason = "model_errors"
                        print(f"[{v}] STOPPED: {consecutive_errors} consecutive model errors (see traces/{eval_id}/)")
                        break
                recorded = {r["task_id"] for r in recs}
                missing = [t["id"] for t in tasks if t["id"] not in recorded]
                errored = [r["task_id"] for r in recs if r["outcome"] == "model_error"]
                cached = sum(r["cached_calls"] for r in recs)
                meta = {
                    "mode": mode, "provider": inner.provider if inner else MOCK_PROVIDER,
                    "model": header["model"], "profile": header["profile"],
                    "date": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
                    "seeds": sorted({t["seed"] for t in tasks}), "n_tasks": len(tasks), "n": len(recs),
                    "suite": args.suite, "split": args.split, "variant": v,
                    "test_split_hash": frozen_hash, "test_split_hash_matches": test_ok,
                    "subset": args.subset, "subsets_file_sha256": subset_sha,
                    "git_commit": commit, "git_dirty": dirty, "eval_id": eval_id, "tag": args.tag,
                    "model_calls": sum(r["model_calls"] for r in recs), "cached_calls": cached, "any_cached": cached > 0,
                    "retried_tasks": [r["task_id"] for r in recs if r["retries"]],
                    "complete": not missing and not errored, "missing_tasks": missing, "errored_tasks": errored,
                    "stop_reason": stop_reason,
                    "budget": {"max_tokens": max_tokens, "max_cost_usd": max_cost, "used_tokens": budget.tokens,
                               "used_cost_usd": round(budget.cost, 6)} if args.real else None,
                    "temperature": inner.params.get("temperature") if inner else None,
                }
                out = write_result(mode, name, {"meta": meta, "records": recs})
                if args.real and meta["complete"]:
                    part.unlink(missing_ok=True)
                ok = sum(r["success"] for r in recs)
                status = "complete" if meta["complete"] else f"INCOMPLETE ({len(missing)} missing, {len(errored)} errored)"
                print(f"== [{mode}] {v}: {ok}/{len(recs)} passed, {status} -> {(out.relative_to(ROOT) if out.is_relative_to(ROOT) else out).as_posix()}")
                written.append(out)
                if stop_reason == "budget_exceeded":
                    break
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)
    return written


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--variant", default="V2", help="comma-separated: " + ",".join(VARIANTS))
    p.add_argument("--split", default="dev", choices=["dev", "test", "all"])
    p.add_argument("--suite", default="tasks", choices=["tasks", "security"])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--mock", action="store_true", help="scripted offline model: tests the harness, not an agent")
    g.add_argument("--real", action="store_true", help="OpenAI-compatible model from .env")
    p.add_argument("--profile", default="realistic", help="mock profile (see agent/mock.py)")
    p.add_argument("--subset", choices=["test", "security"],
                   help="run exactly the pre-registered ids in evals/subsets.json (records the file hash)")
    p.add_argument("--only", help="comma-separated task ids")
    p.add_argument("--limit", type=int)
    p.add_argument("--tag", help="suffix for the results file name")
    p.add_argument("--max-tokens", type=int, default=None,
                   help=f"token budget for the whole run (default: RUN_MAX_TOKENS or {DEFAULT_MAX_TOKENS})")
    p.add_argument("--max-cost", type=float, default=None,
                   help=f"USD budget for the whole run (default: RUN_MAX_COST_USD or {DEFAULT_MAX_COST_USD})")
    p.add_argument("--call-delay", type=float, default=None,
                   help="minimum seconds between model calls (default: LLM_MIN_INTERVAL_S or 0)")
    p.add_argument("--dry-run", action="store_true", help="print call count and token/cost estimate; call no model")
    p.add_argument("--resume", action="store_true", help="continue an interrupted --real run from results/real/partial/")
    p.add_argument("--quiet", action="store_true")
    args = p.parse_args(argv)
    asyncio.run(main_async(args))
    sys.stdout.flush()


if __name__ == "__main__":
    main()
