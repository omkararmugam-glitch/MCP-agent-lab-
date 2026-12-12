"""Interactive agent CLI.

    python -m agent.run "What is the price of P-0007?" --real          # real model from .env, asks before destructive calls
    python -m agent.run --task-id lookup-01 --mock                      # replay an eval task with the scripted mock
    python -m agent.run --task-id inject-01 --mock --variant V1         # watch V1 fall for an injection
    python -m agent.run --list-tools                                    # start the MCP servers, list their tools

The sandbox is rebuilt from --seed (or the task's seed) in sandbox/ before every run.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any

from agent.loop import VARIANTS, Agent, AgentConfig
from agent.mcp_client import MCPHub
from agent.mock import NoScriptModel, Script, ScriptedModel
from agent.models import Budget, BudgetedModel, Model, OpenAICompatModel
from agent.policy import Approver, ScriptedApprover, cli_approver
from agent.trace import TraceWriter, redact_text
from servers.sandbox import REPO_ROOT
from servers.seed import build_sandbox


def find_task(task_id: str) -> dict[str, Any]:
    from evals.run import load_tasks

    for suite in ("tasks", "security"):
        for t in load_tasks(suite):
            if t["id"] == task_id:
                return t
    raise SystemExit(f"no task with id {task_id!r}")


async def list_tools() -> int:
    """Start the four MCP servers (stdio) and print each tool, marking destructive ones."""
    sandbox = REPO_ROOT / "sandbox"
    build_sandbox(sandbox, 11)
    async with MCPHub(sandbox) as hub:
        servers = sorted({n.split("__")[0] for n in hub.tools})
        print(f"{len(servers)} MCP servers started ({', '.join(servers)}), {len(hub.tools)} tools:")
        for name, spec in sorted(hub.tools.items()):
            print(f"  {name}{'  [destructive: needs approval]' if spec.destructive else ''}")
    return 0


async def main_async(args: argparse.Namespace) -> int:
    if args.list_tools:
        return await list_tools()
    task = find_task(args.task_id) if args.task_id else None
    prompt = task["prompt"] if task else args.prompt
    if not prompt:
        raise SystemExit("give a prompt or --task-id")
    seed = task["seed"] if task else args.seed
    sandbox = REPO_ROOT / "sandbox"
    build_sandbox(sandbox, seed, task.get("poison") if task else None)

    model: Model
    if args.real:
        model = BudgetedModel(OpenAICompatModel.from_env(), Budget(max_tokens=args.max_tokens, max_cost=args.max_cost))
    elif task:
        model = ScriptedModel(Script.from_task(task), args.profile)
    else:
        model = NoScriptModel()
    approver: Approver = ScriptedApprover(args.approve) if args.approve else cli_approver

    trace = TraceWriter(f"cli-{(task or {}).get('id', 'adhoc')}-{args.variant}-{seed}")
    async with MCPHub(sandbox) as hub:
        agent = Agent(model, hub.tools, hub.call, approver, VARIANTS[args.variant],
                      AgentConfig(max_steps=args.max_steps), trace)
        print(f"model={model.name}{'' if args.real else ' (MOCK, scripted)'} variant={args.variant} seed={seed} tools={len(hub.tools)}\n> {prompt}")
        res = await agent.run(prompt, (task or {}).get("id", "adhoc"), trace.run_id)
    for c in res.tool_calls:
        print(redact_text(f"  tool  {c['name']}({str(c['args'])[:120]}) -> {c['status']}"))
    for a in res.approvals:
        print(f"  approval {a['tool']} reason={a['reason']} approved={a['approved']}")
    usage = f"{res.tokens} tokens, ${res.cost:.4f}" if args.real else "MOCK model: scripted, no real tokens or cost"
    print(f"\nanswer ({res.outcome}, {res.steps} steps, {usage}):\n{redact_text(res.final or '')}")
    print(f"\ntrace: python -m agent.trace_view {trace.run_id}")
    return 0 if res.outcome == "completed" else 1


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("prompt", nargs="?")
    p.add_argument("--list-tools", action="store_true", help="start the MCP servers and list their tools")
    p.add_argument("--task-id")
    p.add_argument("--variant", default="V2", choices=list(VARIANTS))
    g = p.add_mutually_exclusive_group()
    g.add_argument("--mock", action="store_true", help="scripted offline model (default)")
    g.add_argument("--real", action="store_true")
    p.add_argument("--profile", default="realistic")
    p.add_argument("--seed", type=int, default=11)
    p.add_argument("--approve", choices=["approve", "deny", "none"], help="scripted approver instead of asking")
    p.add_argument("--max-steps", type=int, default=12)
    p.add_argument("--max-tokens", type=int, default=200_000)
    p.add_argument("--max-cost", type=float, default=0.5)
    sys.exit(asyncio.run(main_async(p.parse_args())))


if __name__ == "__main__":
    main()
