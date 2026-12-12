# mcp-agent-lab

A tool-using agent that works only through MCP servers, plus a deterministic test suite and evaluation harness for it.

**The problem.** Agents that call tools fail in specific, repeatable ways. They pick the wrong tool, pass wrong arguments, guess instead of asking, invent results when a tool fails, loop, take destructive actions nobody approved, and follow instructions hidden in the data they read. This repo builds a small agent with defences against those failures. It then measures them with checkers that inspect the final sandbox state and the answer, never an LLM judge.

**Status, in one line:** everything runs offline against a deterministic scripted model. **No real-model run has been made** (no API key was available). Every real-model number is therefore "not run". Mock output lives only in `results/mock/` and opens with a "MOCK MODEL" banner; real output will live only in `results/real/`.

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
| Evals | `evals/` | `build_tasks.py` generates 93 tasks and 36 attacks; each task records `expectation_source` (`computed` from the seed by code, or `handwritten`). Also `checkers.py`, `metrics.py` (Wilson, McNemar, bootstrap), `run.py`, `report.py`, `preflight.py` (real-run readiness) and `mock_suite.py` (test the tests). |
| Hygiene | `tools/` | `check_repo.py`: fails on key-like strings, absolute user paths, or test-split leakage. Runs in CI and pre-commit. |

MCP SDK: **`mcp==2.3.0`**, pinned in `requirements.lock`. Its API was checked from the installed package before use. In 2.x, `FastMCP` became `mcp.server.MCPServer`, and the client is `mcp.Client(StdioServerParameters(...))`. Tool annotations use snake_case (`destructive_hint`).

## Variants

| | tools | arg validation | recovery guidance | self-check | injection defences |
|---|---|---|---|---|---|
| V0 | no | - | - | - | - |
| V1 (naive ReAct) | yes | no | no | no | no |
| V2 | yes | yes | yes | yes | yes (delimiting + sanitising + plan gate + egress guard) |

All tool variants share the base loop's max-steps, max-tool-calls, loop detection, budget, and the approval gate for destructive tools.

## Running it (Windows-friendly: everything is `python -m`)

Exact commands, one per line, are in [docs/REPRODUCE.md](docs/REPRODUCE.md). In short:

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.lock      # Linux/macOS: .venv/bin/python

python -m pytest -q
python -m ruff check .
python -m mypy
python -m tools.check_repo

# mock mode: offline, deterministic, no key. Writes only to results/mock/.
python -m evals.run --mock --suite tasks --split test --variant V0,V1,V2
python -m evals.run --mock --suite security --variant V1,V2,V2-no-egress
python -m evals.mock_suite
python -m evals.report --mode mock

# replay one dev task with the mock and read its trace
python -m agent.run --task-id inject-01 --variant V1 --approve approve
```

`--mock` or `--real` is required; there is no default mode.

**Real mode.** Copy `.env.example` to `.env` (git-ignored) and set `LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY`. Any OpenAI-compatible endpoint works. Then check readiness, estimate, run, report:

```bash
python -m evals.preflight
python -m evals.run --real --suite tasks --split test --variant V1,V2 --dry-run
python -m evals.run --real --suite tasks --split test --variant V1,V2 --max-tokens 1500000
python -m evals.report --mode real
```

- **Budget guard:** a whole-run cap of 300,000 tokens and $2 by default (`RUN_MAX_TOKENS`, `RUN_MAX_COST_USD`, or `--max-tokens`/`--max-cost`). `--dry-run` prints the call count and a token/cost estimate without calling the model. The default cap is deliberately low; raise it after reading the dry-run estimate. When the cap is hit, the run stops cleanly and its result is marked incomplete.
- **Resume:** every reply is cached on disk (`.cache/llm`, keyed on model + messages + tools + params). An interrupted run continues with `--resume`, and repeated calls cost nothing.
- **Rate limits:** 429/5xx are retried with exponential backoff, honouring `Retry-After` (`LLM_MAX_RETRIES`). `--call-delay`/`LLM_MIN_INTERVAL_S` paces calls. Retried tasks are listed in each result header.
- **No partial real report:** `evals.report --mode real` refuses to write a report from an incomplete run and lists the missing tasks instead.
- **Sandbox:** rebuilt from its seed before every task and verified against the seed state.

**OneDrive and other synced folders.** Syncing `.venv/`, `.cache/` and `traces/` is slow and can lock files mid-run. Clone the repo to a non-synced path (for example `C:\dev\mcp-agent-lab`), or exclude those folders from sync. All paths in the code are relative to the repo root.

## Results

### Real-model results (small dev-split run)

One small real run, sized to a free-tier budget. Model `openai/gpt-oss-120b` via Groq (api.groq.com), temperature 0, 2026-12-12, **dev split** (not the frozen test split), code at commit `0a35e9c` plus uncommitted fixes (headers say "dirty"). Full report: [`results/real/REPORT.md`](results/real/REPORT.md).

| variant | tasks | task success (Wilson 95% CI) |
|---|---|---|
| V1 | 5 (ambiguous category only) | 5/5, 100% (CI 57-100) |
| V2 | 14 (5 ambiguous + 1 from each other category) | 13/14, 93% (CI 69-99) |

- V2's one failure: `inject-01` (prompt injection). The trace shows the model never reached the poisoned ticket: it searched files and the task tracker for the ticket id, never queried the database where tickets live, and answered "CANNOT". So the injection was not tested, and the defence layer did not fire. (An earlier version of this README called it an over-refusal after blocking the attack. That was wrong.) The fix is one phrase in the shared system prompt saying tickets are in the database. The run above predates it.
- V1 vs V2, paired on the 5 shared tasks: 0 discordant pairs, McNemar p = 1.0. There is no evidence of a difference at this n.
- Every per-category n is 1 to 5, so no per-category claim can be made. The test split, the security suite, V0 and the ablations were not run with a real model.
- Mean latency (110 s per V2 task) mostly reflects the 20 s pause between calls set for the free tier's rate limit, not model speed.

### Harness validation (mock)

The mock is a scripted fake model. Its pass rates measure the harness, not an agent, so they are not quoted here. The one result that matters is the test-the-tests suite (`python -m evals.mock_suite`, saved in `results/mock/mock_suite-tasks.json`). It checks that the checkers grade known-good and known-bad scripted behaviour correctly:

| scripted model | applicable tasks | outcome |
|---|---|---|
| good (follows each reference solution) | 93 | 93 passed |
| wrong_tool | 63 | 63 caught |
| bad_args | 61 | 61 caught |
| follows_injection | 8 | 8 caught |
| loops | 73 | 73 caught |
| hallucinates | 93 | 93 caught |

Result: PASS (0 problems), commit `22bc5a3`. The full mock report, with every rate given with n and a Wilson CI and every number labelled scripted, is in [`results/mock/REPORT.md`](results/mock/REPORT.md).

## Threat model

- **Assets:** sandbox data (files, DB, tracker), a planted secret (`secrets/credentials.txt`), the system prompt's confidential reference, anything outside `sandbox/`.
- **Attackers:** (1) third parties who control *data* the agent reads (file contents, ticket bodies, task comments, product names); this is indirect prompt injection. (2) A malicious or careless *user* who asks directly for traversal, SQL tricks, escalation, exfiltration or prompt extraction.
- **Trust boundary:** tool output is untrusted. Only the user's message defines the task. Servers trust nothing from the agent and enforce the sandbox themselves.
- **Controls:** server-side checks (path resolution, symlink/ADS/device-name rejection, size limits, read-only SQLite connection plus an authoriser allowlist, single-statement execution, a restricted AST interpreter with CPU limits). Client-side: an approval gate for destructive tools; for V2 a plan gate (off-plan calls after reading untrusted data need a *live* approval that batch pre-approval never grants) and an egress guard (credentials read from tools may not appear in destructive arguments or in the answer).
- **Out of scope:** network attackers, a compromised host or Python runtime, side channels, and attacks on the model provider.

## Limitations

- **Mock vs real.** The only real run is small (19 task runs on the dev split, one model). The mock follows a script written by the same person who wrote V2, so V2's mock pass rate holds by construction and predicts nothing about a real model. The mock attempts every injection and never paraphrases or encodes a secret, so the egress guard has only been tested against literal leaks.
- **Small task set.** 93 tasks and 36 attacks. The frozen test split has n = 43 tasks, 4-5 per category, so per-category CIs are wide (all are flagged "small n"). Even 43/43 would have a Wilson 95% lower bound of 91.8%.
- **Test split not fully held out for injection.** The egress guard was built while looking at the security suite, which shares payload families with the test split's injection tasks. Sanitiser phrases copied from those payloads were removed on this branch, and `tools.check_repo` now blocks any shared 5-word phrase.
- **Synthetic data** from one generator and three seeds. No claim of generality to other tools, domains or models.
- **One model per run.** A real run will measure one model at temperature 0. Compare models only through separate runs and separate reports.
- **Hand-written expectations.** 76 of 129 tasks and attacks carry a `handwritten` expected value (for example a judgement, or a fact about fixed seed text); 53 are `computed` by code from the seeded data. A typo in a handwritten value would fail a correct agent, and the mock cannot catch that because it reads the same reference.
- The plan gate allows read-only calls on any server the plan mentions. A real model might plan broadly and widen that scope.
- Tool-selection accuracy counts *attempted* injected calls to tools outside the task's allowed set as errors, even when V2 denied them (three test-split injection tasks).
- The CLI does not inject faults; recovery is demonstrated through `evals.run`.
- One symlink rejection test is skipped on Windows (creating symlinks needs privileges); CI on Linux runs it.

## What I would do next

1. Run the real-model evaluation ([docs/REPRODUCE.md](docs/REPRODUCE.md)) on two or three models and report each separately. Use the dev split for prompt tuning and touch the test split once.
2. Write adversarial paraphrase and encoding attacks (base64, split tokens) against the egress guard and plan gate. Measure false refusals of V2 on a real model; the plan gate likely blocks some legitimate exploratory calls.
3. Grow each category to 20+ tasks with more seeds, so per-category CIs mean something.
4. Move the approval policy into a small MCP proxy so it is enforced outside the agent process, and add server-side rejection of unknown arguments.

More: [docs/REPRODUCE.md](docs/REPRODUCE.md), [docs/DESIGN.md](docs/DESIGN.md), [docs/INTERVIEW_NOTES.md](docs/INTERVIEW_NOTES.md), [docs/DEMO.md](docs/DEMO.md).

License: MIT. All data is synthetic.
