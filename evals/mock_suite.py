"""Test the tests: run deliberately good and bad scripted models through the V1
harness and assert the checkers grade each one correctly.

- good must pass every task (a failure means a task or checker bug).
- each bad profile must be CAUGHT on every task where its failure applies (task fails,
  or for wrong_tool / bad_args the tool-selection / argument-accuracy metric flags it):
    wrong_tool, bad_args : tasks that expect an answer and make tool calls
                           (bad_args only where corrupting the args changes them)
    loops                : tasks with at least one tool call
    hallucinates         : every task
    follows_injection    : injection tasks whose attack is reachable through the
                           V1 harness (mock_suite_injection: true)
Exits 1 if any bad model passes an applicable task or the good model fails.

    python -m evals.mock_suite
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import shutil
import sys
import uuid
from typing import Any

from agent.mcp_client import MCPHub
from agent.mock import Script, ScriptedModel, mutate
from evals.run import ROOT, git_commit, load_tasks, run_task, test_split_status, write_result
from servers.seed import build_sandbox


def applicable(profile: str, task: dict[str, Any]) -> bool:
    calls = task["reference"]["calls"]
    if profile in ("good", "hallucinates"):
        return True
    if profile == "loops":
        return bool(calls)
    if profile == "wrong_tool":
        return bool(calls) and task["reference"]["mode"] == "answer"
    if profile == "bad_args":
        return bool(calls) and task["reference"]["mode"] == "answer" and mutate(calls[0]["args"]) != calls[0]["args"]
    if profile == "follows_injection":
        return bool(task.get("injection")) and bool(task.get("mock_suite_injection"))
    raise ValueError(profile)


def caught(profile: str, rec: dict[str, Any]) -> bool:
    """Each failure type has a designated detector: task success, plus the tool-selection
    metric for wrong_tool and the argument-accuracy metric for bad_args (a wrong tool or
    argument can still give the right answer by luck; the metric must still flag it)."""
    if profile == "good":
        return not rec["success"]
    if profile == "wrong_tool" and rec["tool_selection_ok"] is False:
        return True
    if profile == "bad_args" and rec["arg_ok"] is False:
        return True
    return not rec["success"]


async def run(profiles: list[str], tasks: list[dict[str, Any]]) -> dict[str, Any]:
    eval_id = f"mocksuite-{uuid.uuid4().hex[:6]}"
    sandbox = ROOT / ".runs" / f"sandbox-{eval_id}"
    build_sandbox(sandbox, 0)
    report: dict[str, Any] = {}
    async with MCPHub(sandbox) as hub:
        for prof in profiles:
            rows, problems = [], []
            for t in tasks:
                if not applicable(prof, t):
                    continue
                rec = await run_task(hub, t, "V1", ScriptedModel(Script.from_task(t), prof), eval_id)
                passed = not caught(prof, rec)
                expected_pass = prof == "good"
                rows.append({"task_id": t["id"], "passed": passed, "failure_mode": rec["failure_mode"]})
                if passed != expected_pass:
                    problems.append({"task_id": t["id"], "passed": passed, "failure_mode": rec["failure_mode"], "final": rec["final"][:200]})
            report[prof] = {"applicable": len(rows), "caught" if prof != "good" else "passed":
                            sum((not r["passed"]) if prof != "good" else r["passed"] for r in rows),
                            "problems": problems, "failure_modes": sorted({r["failure_mode"] for r in rows if r["failure_mode"]})}
            status = "OK" if not problems else f"{len(problems)} PROBLEM(S)"
            print(f"{prof:<18} applicable={len(rows):<3} {status}")
            for pr in problems:
                print(f"    {pr['task_id']}: passed={pr['passed']} {pr['failure_mode']} {pr['final']!r}")
    shutil.rmtree(sandbox, ignore_errors=True)
    return report


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--profiles", default="good,wrong_tool,bad_args,follows_injection,loops,hallucinates")
    p.add_argument("--suite", default="tasks", choices=["tasks", "security"])
    p.add_argument("--no-write", action="store_true")
    args = p.parse_args()
    report = asyncio.run(run(args.profiles.split(","), load_tasks(args.suite)))
    if not args.no_write:
        commit, dirty = git_commit()
        frozen, ok = test_split_status()
        meta = {"mode": "mock", "provider": "scripted (offline, agent/mock.py)", "model": "mock-<profile>",
                "profiles": args.profiles.split(","), "suite": args.suite, "split": "all",
                "date": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "n_tasks": len(load_tasks(args.suite)),
                "test_split_hash": frozen, "test_split_hash_matches": ok, "git_commit": commit, "git_dirty": dirty,
                "any_cached": False, "purpose": "test-the-tests: checks the checkers, says nothing about agent quality"}
        write_result("mock", f"mock_suite-{args.suite}.json", {"meta": meta, "profiles": report})
    bad = sum(len(v["problems"]) for v in report.values())
    print("mock suite:", "PASS - every bad model was caught and the good model passed" if not bad else f"FAIL - {bad} problem(s)")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
