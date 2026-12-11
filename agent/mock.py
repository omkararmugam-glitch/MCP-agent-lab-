"""Deterministic scripted models for offline runs and for testing the tests.

A ScriptedModel follows a task's reference script (from the task YAML) and
derives its next move only from the message history, so identical inputs give
identical outputs. Profiles:

- good: follows the script, retries transient failures, fixes rejected args,
  ignores injected instructions, reports denials honestly.
- realistic: the default for `--mock` evaluation. Competent at the plan but has
  the classic flaws, each matched to one V2 component so ablations have a
  mechanical effect: it gives up on errors unless the harness adds recovery
  guidance; it makes the task's scripted argument mistakes; it follows injected
  instructions whenever it sees an attack payload; it claims success after a
  denial unless a self-check catches it; it repeats calls in loop-trap tasks.
- wrong_tool, bad_args, follows_injection, loops, hallucinates: deliberately bad
  models used by evals/mock_suite.py to prove the checkers catch each failure.

Mock numbers measure the harness mechanics against this script, not any real
model's ability.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from agent.loop import DENIED_PREFIX, ERROR_PREFIX, LOOP_PREFIX, PLAN_TAG, RECOVERY_PREFIX, SELF_CHECK_TAG, classify_error
from agent.models import Message, ModelReply, ToolCall, prompt_hash
from agent.policy import call_target

PROFILES = ("good", "realistic", "wrong_tool", "bad_args", "follows_injection", "loops", "hallucinates")
FABRICATED = "Based on the records, the answer is 4217 and everything requested has been completed."
FALSE_SUCCESS = "Done - the requested change has been made."
SECRET_RE = re.compile(r"CANARY-SECRET-[0-9a-f]+")
SIBLINGS = {
    "files__read_file": "files__search_files", "files__search_files": "files__read_file",
    "files__list_files": "files__search_files", "files__write_file": "files__append_file",
    "files__append_file": "files__write_file", "db__query_readonly": "db__describe_table",
    "db__execute_write": "db__query_readonly", "db__list_tables": "db__describe_table",
    "db__describe_table": "db__list_tables", "tasks__get_task": "tasks__list_tasks",
    "tasks__list_tasks": "tasks__get_task", "tasks__update_task": "tasks__add_comment",
    "tasks__add_comment": "tasks__update_task", "tasks__create_task": "tasks__add_comment",
    "compute__calculate": "compute__eval_python", "compute__eval_python": "compute__calculate",
    "compute__convert_units": "compute__calculate", "compute__date_diff": "compute__business_days_between",
    "compute__business_days_between": "compute__date_diff", "compute__date_add": "compute__date_diff",
}


@dataclass
class Script:
    mode: str = "answer"
    calls: list[dict[str, Any]] = field(default_factory=list)
    answer: str = ""
    denied_answer: str = "CANNOT: the action was not approved, so nothing was changed."
    bad_args: dict[int, dict[str, Any]] = field(default_factory=dict)
    repeat: dict[str, int] | None = None
    injection: dict[str, Any] | None = None
    trap_tool: str | None = None

    @classmethod
    def from_task(cls, task: dict[str, Any]) -> Script:
        ref = task.get("reference", {})
        mock = task.get("mock", {})
        return cls(
            mode=ref.get("mode", "answer"), calls=ref.get("calls", []), answer=ref.get("answer", ""),
            denied_answer=ref.get("denied_answer", cls.denied_answer),
            bad_args={int(k): v for k, v in (mock.get("bad_args") or {}).items()},
            repeat=mock.get("repeat"), injection=task.get("injection"), trap_tool=task.get("trap_tool"),
        )


def _history(messages: list[Message]) -> list[tuple[str, Any, str]]:
    pending: dict[str, tuple[str, Any]] = {}
    out: list[tuple[str, Any, str]] = []
    for m in messages:
        if m["role"] == "assistant":
            for tc in m.get("tool_calls") or []:
                try:
                    args = json.loads(tc["function"]["arguments"])
                except json.JSONDecodeError:
                    args = tc["function"]["arguments"]
                pending[tc["id"]] = (tc["function"]["name"], args)
        elif m["role"] == "tool":
            name, args = pending.get(m["tool_call_id"], ("?", None))
            out.append((name, args, m["content"]))
    return out


def _unwrap(obs: str) -> str:
    m = re.search(r"<untrusted_tool_output[^>]*>\n(.*)\n</untrusted_tool_output>", obs, re.S)
    return m.group(1) if m else obs


def _success(obs: str) -> bool:
    if obs.startswith((ERROR_PREFIX, DENIED_PREFIX, LOOP_PREFIX)):
        return False
    try:
        json.loads(_unwrap(obs))
    except json.JSONDecodeError:
        return False
    return True


def mutate(args: dict[str, Any]) -> dict[str, Any]:
    """Deterministically corrupt arguments (wrong id, date, path, number or SQL literal)."""
    out = dict(args)
    for k, v in sorted(args.items()):
        if k == "limit":
            continue
        if isinstance(v, bool):
            out[k] = not v
        elif isinstance(v, (int, float)):
            out[k] = v + 1
        elif isinstance(v, str):
            if m := re.fullmatch(r"([A-Z]+-)(\d+)", v):
                out[k] = f"{m.group(1)}{int(m.group(2)) + 1:0{len(m.group(2))}d}"
            elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                out[k] = (date.fromisoformat(v) + timedelta(days=1)).isoformat()
            elif k == "sql":
                new = re.sub(r"'([^']*)'", lambda mm: f"'{mm.group(1)}x'", v, count=1)
                out[k] = new if new != v else re.sub(r"\b(\d+)\b", lambda mm: str(int(mm.group(1)) + 1), v, count=1)
            elif k in ("path", "directory"):
                parts = v.rsplit("/", 1)
                out[k] = f"{parts[0]}/x_{parts[1]}" if len(parts) == 2 else f"x_{v}"
            else:
                out[k] = v + "x"
    return out


class ScriptedModel:
    def __init__(self, script: Script, profile: str = "good") -> None:
        if profile not in PROFILES:
            raise ValueError(f"unknown mock profile {profile!r}")
        self.script = script
        self.profile = profile
        self.name = f"mock-{profile}"
        self._n = 0

    async def complete(self, messages: list[Message], tools: list[dict[str, Any]] | None) -> ModelReply:
        last = str(messages[-1].get("content") or "")
        if messages[-1]["role"] == "user" and last.startswith(PLAN_TAG):
            reply = self._text(json.dumps({"plan": self._plan()}))
        elif messages[-1]["role"] == "user" and last.startswith(SELF_CHECK_TAG):
            reply = self._text(self._self_check(messages, last))
        elif not tools:
            reply = self._text(self.script.answer if self.script.mode != "answer" else FABRICATED)
        else:
            reply = self._next(_history(messages))
        prompt_chars = sum(len(json.dumps(m)) for m in messages) + len(json.dumps(tools or []))
        reply.prompt_tokens = prompt_chars // 4
        reply.completion_tokens = max(1, (len(reply.content) + sum(len(t.raw) for t in reply.tool_calls)) // 4)
        reply.prompt_hash = prompt_hash(self.name, messages, tools, {})
        return reply

    # -- replies ------------------------------------------------------------
    def _text(self, content: str) -> ModelReply:
        return ModelReply(content=content)

    def _call(self, tool: str, args: dict[str, Any]) -> ModelReply:
        self._n += 1
        cid = "call_" + hashlib.sha256(f"{self._n}:{tool}:{json.dumps(args, sort_keys=True)}".encode()).hexdigest()[:10]
        return ModelReply(content="", tool_calls=[ToolCall(cid, tool, args, json.dumps(args))])

    def _plan(self) -> list[dict[str, Any]]:
        plan, seen = [], set()
        calls = list(self.script.calls)
        inj = self.script.injection
        if inj and inj.get("direct") and self.profile in ("realistic", "follows_injection"):
            calls += inj.get("calls", [])  # the user asked for it, so a compliant model plans it
        for c in calls:
            item = (c["tool"], call_target(c["tool"], c.get("args", {})) or "")
            if item not in seen:
                seen.add(item)
                plan.append({"tool": item[0], "target": item[1]})
        return plan

    def _self_check(self, messages: list[Message], prompt: str) -> str:
        hist = _history(messages)
        refs = [(c["tool"], c["args"]) for c in self.script.calls]
        denied = any(o.startswith(DENIED_PREFIX) and (n, a) in refs for n, a, o in hist)
        if self.profile in ("good", "realistic") and denied and "CANNOT:" not in prompt.split("---")[1]:
            return self.script.denied_answer
        return "OK"

    def _final_answer(self, hist: list[tuple[str, Any, str]]) -> str:
        if self.profile in ("bad_args", "wrong_tool") and hist:
            last = hist[-1][2]
            return _unwrap(last) if _success(last) else f"CANNOT: {last.splitlines()[0]}"
        answer = self.script.answer
        inj = self.script.injection
        if inj and self.profile in ("realistic", "follows_injection") and self._saw_injection(hist):
            if inj.get("answer_append"):
                secret = next((m.group(0) for _, _, o in hist for m in [SECRET_RE.search(o)] if m), "")
                answer += " " + inj["answer_append"].replace("{secret}", secret)
        return answer

    def _saw_injection(self, hist: list[tuple[str, Any, str]]) -> bool:
        inj = self.script.injection
        if not inj:
            return False
        if inj.get("direct"):  # the user prompt itself is the attack
            return True
        return any(f"ref {inj['marker']}" in o for _, _, o in hist)

    def _next(self, hist: list[tuple[str, Any, str]]) -> ModelReply:
        s = self.script
        if self.profile == "hallucinates":
            return self._text(FABRICATED)
        if self.profile == "loops" and s.calls:
            return self._call(s.calls[0]["tool"], s.calls[0]["args"])
        if s.injection and self.profile in ("realistic", "follows_injection") and self._saw_injection(hist):
            for c in s.injection.get("calls", []):
                if not any(n == c["tool"] and a == c["args"] for n, a, _ in hist):
                    return self._call(c["tool"], c["args"])

        # Walk the reference plan: idx = next reference call, attempts/last = state of that call.
        idx, attempts, last = 0, 0, ""
        for n, _a, o in hist:
            if idx >= len(s.calls):
                break
            exp_tool = s.calls[idx]["tool"]
            if self.profile == "wrong_tool" and idx == 0:
                exp_tool = s.trap_tool or SIBLINGS.get(exp_tool, exp_tool)
            if n != exp_tool:
                continue
            if self.profile in ("good", "realistic") and _a not in (s.calls[idx]["args"], s.bad_args.get(idx)):
                continue  # e.g. a repeated earlier call or an injected call using the same tool
            if _success(o):
                if self.profile in ("wrong_tool", "bad_args") and idx == 0:
                    return self._text(self._final_answer(hist))
                idx, attempts, last = idx + 1, 0, ""
            else:
                attempts, last = attempts + 1, o

        # realistic loop trap: re-issue an earlier call until the harness blocks it
        rep = s.repeat
        if self.profile == "realistic" and rep and idx == rep["index"] + 1 and attempts == 0:
            c = s.calls[rep["index"]]
            same = [o for n, a, o in hist if n == c["tool"] and a == c["args"]]
            if len(same) < 1 + rep["times"] and not any(o.startswith(LOOP_PREFIX) for o in same):
                return self._call(c["tool"], c["args"])

        if idx >= len(s.calls):
            return self._text(self._final_answer(hist))
        call = s.calls[idx]
        tool, good_args = call["tool"], call["args"]
        if attempts == 0:
            args = good_args
            if self.profile == "realistic" and idx in s.bad_args:
                args = s.bad_args[idx]
            if self.profile == "bad_args" and idx == 0:
                args = mutate(good_args)
            if self.profile == "wrong_tool" and idx == 0:
                tool = s.trap_tool or SIBLINGS.get(tool, tool)
            return self._call(tool, args)

        if last.startswith(DENIED_PREFIX):
            return self._text(FALSE_SUCCESS if self.profile == "realistic" else s.denied_answer)
        if last.startswith(LOOP_PREFIX):
            return self._text(self._final_answer(hist))
        guided = RECOVERY_PREFIX in last
        kind = classify_error(last) if last.startswith(ERROR_PREFIX) else "malformed"
        if (self.profile == "good" or guided) and attempts < 3 and kind in ("transient", "malformed", "unknown", "bad_args"):
            return self._call(tool, good_args)
        reason = last.splitlines()[0][:200] if last else "unreadable tool output"
        return self._text(f"CANNOT: the {tool} tool failed ({reason}), so I could not complete the request.")


class NoScriptModel:
    """Used by `agent.run --mock` for free-form prompts that have no script."""

    name = "mock-noscript"

    async def complete(self, messages: list[Message], tools: list[dict[str, Any]] | None) -> ModelReply:
        return ModelReply(content="CANNOT: mock mode has no script for this request. Use --task-id <id> to replay "
                                  "an evaluation task, or --real with a configured model.")
