"""Readable view of a JSONL trace.

    python -m agent.trace_view <run id | path>       e.g.  python -m agent.trace_view inject-01-V1
"""

from __future__ import annotations

import json
import sys
from typing import Any

from agent.trace import load_trace


def render(events: list[dict[str, Any]]) -> str:
    lines = []
    for e in events:
        k = e["event"]
        if k == "run_start":
            lines.append(f"RUN {e['run_id']}  task={e['task_id']} variant={e['variant']} model={e['model']}\n  user: {e['prompt']}")
        elif k == "plan":
            lines.append(f"  plan: {json.dumps(e['plan'])}")
        elif k == "model_call":
            calls = ", ".join(f"{t['name']}({json.dumps(t['args'])[:80]})" for t in e["tool_calls"])
            body = f"-> {calls}" if calls else f"says: {e['content'][:300]!r}"
            lines.append(f"  [{e['purpose']}] model {e['prompt_tokens']}+{e['completion_tokens']} tok "
                         f"{e['latency_s']}s{' cached' if e.get('cached') else ''} {body}")
        elif k == "approval":
            lines.append(f"  APPROVAL {e['tool']} reason={e['reason']} -> {'approved' if e['approved'] else 'DENIED'} ({e['why']})")
        elif k == "tool_call":
            out = e.get("error") or (e.get("result") or "")
            lines.append(f"  tool {e['name']} [{e['status']}] {e.get('duration_s', 0)}s: {str(out)[:200]!r}")
        elif k == "loop_blocked":
            lines.append(f"  LOOP blocked {e['tool']} (block #{e['blocks']})")
        elif k in ("self_check_revised", "egress_redacted", "budget_exceeded", "model_error"):
            lines.append(f"  {k.upper()}: {json.dumps({x: y for x, y in e.items() if x not in ('ts', 'run_id', 'event')})[:300]}")
        elif k == "run_end":
            lines.append(f"END outcome={e['outcome']} mode={e['mode']} steps={e['steps']} tool_calls={e['n_tool_calls']} "
                         f"tokens={e['tokens']} cost=${e['cost']:.4f} latency={e['latency_s']}s\n  final: {e['final']}")
    return "\n".join(lines)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    print(render(load_trace(sys.argv[1])))


if __name__ == "__main__":
    main()
