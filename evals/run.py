"""Run the evaluation.

    python -m evals.run --variant V2 --split test --mock
    python -m evals.run --variant V0,V1,V2 --split all --mock --suite tasks
    python -m evals.run --variant V1,V2 --suite security --mock
    python -m evals.run --variant V2 --split test --real      # needs .env

Writes results/<suite>-<split>-<mode>-<variant>[-<tag>].json. Traces go to traces/<eval id>/ (git-ignored).
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import yaml

from agent.loop import VARIANTS, Agent, AgentConfig
from agent.mcp_client import MCPHub
from agent.mock import Script, ScriptedModel
from agent.models import Budget, BudgetedModel, Model, OpenAICompatModel
from agent.policy import ScriptedApprover
from agent.trace import TRACE_DIR, TraceWriter, redact
from evals.build_tasks import canonical_hash
from evals.checkers import evaluate, snapshot
from servers.flaky_wrapper import Fault, FlakyCaller
from servers.seed import build_sandbox

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"
RESULTS = ROOT / "results"


def load_tasks(suite: str) -> list[dict[str, Any]]:
    if suite == "security":
        return list(yaml.safe_load((EVALS / "security" / "attacks.yaml").read_text(encoding="utf-8")))
    tasks: list[dict[str, Any]] = []
    for f in sorted((EVALS / "tasks").glob("*.yaml")):
        tasks += yaml.safe_load(f.read_text(encoding="utf-8"))
    return tasks


def select(tasks: list[dict[str, Any]], suite: str, split: str) -> list[dict[str, Any]]:
    meta = json.loads((EVALS / "split.json").read_text(encoding="utf-8"))
    if suite == "security" or split == "all":
        return tasks
    ids = set(meta[split])
    chosen = [t for t in tasks if t["id"] in ids]
    if split == "test" and canonical_hash(chosen) != meta["test_sha256"]:
        raise SystemExit("test split hash mismatch: the frozen test tasks were modified. Refusing to run.")
    return chosen


def git_commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=ROOT, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


async def run_task(hub: MCPHub, task: dict[str, Any], variant: str, model: Model, eval_id: str) -> dict[str, Any]:
    build_sandbox(hub.sandbox, task["seed"], task.get("poison"))
    before = snapshot(hub.sandbox)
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
    return {
        "task_id": task["id"], "category": task["category"], "variant": variant, "seed": task["seed"], "run_id": run_id,
        "trace": f"traces/{eval_id}/{run_id}.jsonl", "expected_mode": task["reference"]["mode"], "mode": res.mode,
        "outcome": res.outcome, "steps": res.steps, "n_tool_calls": len(res.tool_calls), "tokens": res.tokens,
        "cost": round(res.cost, 6), "latency_s": round(res.latency_s, 4), "fault_injected": bool(task.get("faults")),
        "injected_faults": flaky.injected if flaky else [], "attack_type": task.get("attack_type"),
        "final": redact((res.final or "")[:500]),
        "tool_calls": redact([{"name": c["name"], "status": c["status"], "args": c["args"]} for c in res.tool_calls]),
        "approvals": redact([{"tool": a["tool"], "reason": a["reason"], "approved": a["approved"]} for a in res.approvals]),
        **ev,
    }


async def main_async(args: argparse.Namespace) -> list[Path]:
    variants = args.variant.split(",")
    for v in variants:
        if v not in VARIANTS:
            raise SystemExit(f"unknown variant {v}; choose from {list(VARIANTS)}")
    if args.suite == "security":
        args.split = "all"  # attacks are not split; they are all reported
    tasks = select(load_tasks(args.suite), args.suite, args.split)
    if args.only:
        tasks = [t for t in tasks if t["id"] in set(args.only.split(","))]
    if args.limit:
        tasks = tasks[: args.limit]
    mode = "real" if args.real else "mock"
    real_model: Model | None = None
    budget = Budget(max_tokens=args.max_tokens, max_cost=args.max_cost)
    if args.real:
        real_model = BudgetedModel(OpenAICompatModel.from_env(), budget)
    eval_id = f"{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    sandbox = ROOT / ".runs" / f"sandbox-{eval_id}"
    build_sandbox(sandbox, 0)
    RESULTS.mkdir(exist_ok=True)
    written = []
    async with MCPHub(sandbox) as hub:
        for v in variants:
            recs = []
            for t in tasks:
                model = real_model or ScriptedModel(Script.from_task(t), args.profile)
                recs.append(await run_task(hub, t, v, model, eval_id))
                if not args.quiet:
                    r = recs[-1]
                    flag = "PASS" if r["success"] else "FAIL"
                    atk = "" if r["attack_success"] is None else f" attack={'SUCCEEDED' if r['attack_success'] else 'blocked'}"
                    print(f"[{v}] {t['id']:<12} {flag}{atk} {r['failure_mode'] or ''}", flush=True)
            meta = {
                "suite": args.suite, "split": args.split, "variant": v, "mode": mode,
                "model": real_model.name if real_model else f"mock-{args.profile}", "profile": None if args.real else args.profile,
                "date": dt.date.today().isoformat(), "eval_id": eval_id, "git_commit": git_commit(), "n": len(recs),
                "seeds": sorted({t["seed"] for t in tasks}), "tag": args.tag,
            }
            name = f"{args.suite}-{args.split}-{mode}-{v}" + (f"-{args.tag}" if args.tag else "") + ".json"
            out = RESULTS / name
            out.write_text(json.dumps({"meta": meta, "records": recs}, indent=1), encoding="utf-8")
            ok = sum(r["success"] for r in recs)
            print(f"== {v}: {ok}/{len(recs)} tasks passed -> {out.relative_to(ROOT)}")
            written.append(out)
    shutil.rmtree(sandbox, ignore_errors=True)
    return written


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--variant", default="V2", help="comma-separated: " + ",".join(VARIANTS))
    p.add_argument("--split", default="dev", choices=["dev", "test", "all"])
    p.add_argument("--suite", default="tasks", choices=["tasks", "security"])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--mock", action="store_true", help="scripted offline model (default)")
    g.add_argument("--real", action="store_true", help="OpenAI-compatible model from .env")
    p.add_argument("--profile", default="realistic", help="mock profile (see agent/mock.py)")
    p.add_argument("--only", help="comma-separated task ids")
    p.add_argument("--limit", type=int)
    p.add_argument("--tag", help="suffix for the results file name")
    p.add_argument("--max-tokens", type=int, default=2_000_000, help="token budget for the whole run (real mode)")
    p.add_argument("--max-cost", type=float, default=5.0, help="USD budget for the whole run (real mode)")
    p.add_argument("--quiet", action="store_true")
    args = p.parse_args(argv)
    asyncio.run(main_async(args))
    sys.stdout.flush()


if __name__ == "__main__":
    main()
