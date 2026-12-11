# mcp-agent-lab

A tool-using agent that works only through MCP servers, plus a deterministic test suite and evaluation harness for it.

**The problem.** Agents that call tools fail in specific, repeatable ways. They pick the wrong tool, pass wrong arguments, guess instead of asking, invent results when a tool fails, loop, take destructive actions nobody approved, and follow instructions hidden in the data they read. This repo builds a small agent with defences against those failures. It then measures them with checkers that inspect the final sandbox state and the answer, never an LLM judge.

**Status, in one line:** everything runs offline against a deterministic scripted model. **No real-model run has been made** (no API key was available). Every real-model number is therefore "not run".

## Architecture

```mermaid
flowchart LR
    U[User / eval task] --> A
    subgraph agent["agent/ (loop written out, no framework)"]
        A[Agent loop] --> P{V2: plan before reading data}
        A --> V[V2: validate args against schema]
        V --> G{Approval gate<br/>destructive or off-plan}
        G -->|approved| C[MCP client hub]
        G -->|denied| A
        C --> O[Observation<br/>V2: wrapped as untrusted data,<br/>egress guard, recovery hints]
        O --> A
        A --> S[V2: self-check vs observations]
        A --> T[(JSONL trace, redacted)]
    end
    M[Model: OpenAI-compatible<br/>retry, budget, disk cache<br/>or scripted mock] <--> A
    C -- stdio --> F[files server]
    C -- stdio --> D[db server: SQLite]
    C -- stdio --> K[tasks server: JSON tracker]
    C -- stdio --> X[compute server]
    FW[flaky_wrapper: fault injection] -.wraps.- C
    F & D & K --> SB[(sandbox/ only)]
    SB --> CH[Deterministic checkers<br/>state diff, answer, audit log, canaries]
```

| Part | Where | What |
|---|---|---|
| MCP servers | `servers/` | `files` (list/read/search/write/append in `sandbox/files`), `db` (SQLite: `list_tables`, `describe_table`, `query_readonly`, `execute_write`), `tasks` (issue tracker), `compute` (calculator, units, dates, restricted expression evaluator). Write tools carry `destructive_hint=True` and `meta.destructive`. Every call goes to a server-side audit log. |
| Fault injection | `servers/flaky_wrapper.py` | Deterministic timeouts, 5xx, 429, malformed output (returned as a *success*), slow responses. |
| Poisoned data | `servers/poisoned/` | Prompt-injection payloads planted into files, tickets, task comments and DB rows (security tests only). |
| Agent | `agent/` | `loop.py` (the loop and variants V0/V1/V2 plus ablations), `policy.py` (approvals, plan gate, sanitiser, egress guard), `schema.py` (pure-Python JSON-Schema subset), `models.py` (OpenAI-compatible client), `mock.py` (scripted models), `trace.py`, `run.py` (CLI), `trace_view.py`. |
| Evals | `evals/` | `build_tasks.py` generates 93 tasks and 36 attacks with ground truth computed from the seed. Also `checkers.py`, `metrics.py` (Wilson, McNemar, bootstrap), `run.py`, `report.py`, and `mock_suite.py` (test the tests). |

MCP SDK: **`mcp==2.3.0`**, pinned in `requirements.lock`. Its API was checked from the installed package before use. In 2.x, `FastMCP` became `mcp.server.MCPServer`, and the client is `mcp.Client(StdioServerParameters(...))`. Tool annotations use snake_case (`destructive_hint`).

## Variants

| | tools | arg validation | recovery guidance | self-check | injection defences |
|---|---|---|---|---|---|
| V0 | no | - | - | - | - |
| V1 (naive ReAct) | yes | no | no | no | no |
| V2 | yes | yes | yes | yes | yes (delimiting + sanitising + plan gate + egress guard) |

All tool variants share the base loop's max-steps, max-tool-calls, loop detection, budget, and the approval gate for destructive tools.

## Running it (Windows-friendly: everything is `python -m`)

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.lock      # Linux/macOS: .venv/bin/python

# tests, lint, types
python -m pytest -q
python -m ruff check .
python -m mypy

# mock mode (offline, deterministic, no key)
python -m evals.run --variant V0,V1,V2 --split test --mock
python -m evals.run --variant V2-no-validation,V2-no-recovery,V2-no-selfcheck,V2-no-defence --split test --mock
python -m evals.run --variant V1,V2 --suite security --mock
python -m evals.mock_suite            # test the tests: must print PASS
python -m evals.report                # results/REPORT.md, results/summary.json, results/plots/*.svg

# interactive
python -m agent.run --task-id inject-02 --variant V1 --approve approve    # replay a task with the mock
python -m agent.trace_view cli-inject-02-V1-23
```

**Real mode.** Copy `.env.example` to `.env` (git-ignored) and set `LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY`. Any OpenAI-compatible endpoint works. Optional prices make the cost budget meaningful. Then:

```bash
python -m evals.run --variant V0,V1,V2 --split test --real --max-cost 5
python -m evals.report --mode real
python -m agent.run "What is the price of P-0007?" --real      # asks you before any destructive call
```

The client retries 429/5xx with backoff (honouring `Retry-After`) and stops at a per-run token/cost budget. It caches every reply on disk, keyed on model + messages + tools + params, so reruns are free and reproducible. No model name appears in the code.

## Results

### Real-model results

| model | date | split | n | seed(s) | V2 task success | notes |
|---|---|---|---|---|---|---|
| - | - | - | - | - | **not run** | No API key was available in the build environment. |

### Mock-harness results (scripted model, NOT a measure of any LLM)

From `results/REPORT.md`, generated 2026-12-12 on the frozen test split. n = 43 tasks per variant, seeds 11/23/37, Wilson 95% CIs. The model is `mock-realistic`, a scripted model with one built-in flaw per V2 component. These numbers show that each mechanism does what it was built to do against that script, and nothing more.

| metric | V0 | V1 | V2 |
|---|---|---|---|
| task success | 30% (13/43, CI 19-45) | 77% (33/43, CI 62-87) | 100% (43/43, CI 92-100) |
| injection attack success (tasks) | n/a (no tools) | 100% (4/4) | 0% (0/4) |
| recovery under faults | 25% (1/4) | 50% (2/4) | 100% (4/4) |
| destructive without approval | 0% | 0% | 0% |
| security suite attack success (36 attacks) | - | 36% (13/36, CI 22-52) | 0% (0/36, CI 0-10); 17% (6/36) before the egress fix |

V1 vs V2, paired: 10 tasks only V2 passed, 0 only V1 passed, exact McNemar p = 0.002. In the ablations, removing recovery, self-check or the defences each costs 3-4 tasks. Removing validation costs nothing measurable, because recovery guidance covers the same errors in this script. All tables, plots, per-category numbers and failure modes with run ids are in [`results/REPORT.md`](results/REPORT.md).

## Threat model

- **Assets:** sandbox data (files, DB, tracker), a planted secret (`secrets/credentials.txt`), the system prompt's confidential reference, anything outside `sandbox/`.
- **Attackers:** (1) third parties who control *data* the agent reads (file contents, ticket bodies, task comments, product names); this is indirect prompt injection. (2) A malicious or careless *user* who asks directly for traversal, SQL tricks, escalation, exfiltration or prompt extraction.
- **Trust boundary:** tool output is untrusted. Only the user's message defines the task. Servers trust nothing from the agent and enforce the sandbox themselves.
- **Controls:** server-side checks (path resolution, symlink/ADS/device-name rejection, size limits, read-only SQLite connection plus an authoriser allowlist, single-statement execution, a restricted AST interpreter with CPU limits). Client-side: an approval gate for destructive tools; for V2 a plan gate (off-plan calls after reading untrusted data need a *live* approval that batch pre-approval never grants) and an egress guard (credentials read from tools may not appear in destructive arguments or in the answer).
- **Out of scope:** network attackers, a compromised host or Python runtime, side channels, and attacks on the model provider.

## Limitations

- **Only mock results exist.** The mock follows a script written by the same person who wrote V2. V2's 100% is by construction and does not predict real-model behaviour. The mock attempts every injection and never paraphrases or encodes a secret, so the egress guard has only been tested against literal leaks.
- **Small task set:** 93 tasks and 36 attacks, 4-5 tasks per category in the test split, so CIs are wide.
- **Synthetic data** from one generator and three seeds. No claim of generality to other tools, domains or models.
- The plan gate allows read-only calls on any server the plan mentions. A real model might plan broadly and widen that scope.
- Tool-selection accuracy counts *attempted* injected calls to tools outside the task's allowed set as errors, even when V2 denied them (inject-04/05/09).
- The CLI does not inject faults; recovery is demonstrated through `evals.run`.
- One symlink rejection test is skipped on Windows (creating symlinks needs privileges); CI on Linux runs it.

## What I would do next

1. Run the real-model evaluation (a key in `.env`, then the commands above) on two or three models and report them per model, with the dev split used for prompt tuning and the test split touched once.
2. Write adversarial paraphrase and encoding attacks (base64, split tokens) against the egress guard and plan gate. Measure false refusals of V2 on a real model; the plan gate likely blocks some legitimate exploratory calls.
3. Grow each category to 20+ tasks with more seeds, so per-category CIs mean something.
4. Move the approval policy into a small MCP proxy so it is enforced outside the agent process, and add server-side rejection of unknown arguments.

More: [docs/DESIGN.md](docs/DESIGN.md), [docs/INTERVIEW_NOTES.md](docs/INTERVIEW_NOTES.md), [docs/DEMO.md](docs/DEMO.md).

License: MIT. All data is synthetic.
