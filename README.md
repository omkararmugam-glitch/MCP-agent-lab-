# mcp-agent-lab

A tool-using agent that acts only through four MCP servers (files, a SQLite shop database, an issue tracker, a calculator), and a deterministic test suite that measures how it fails. The agent loop is written out by hand in three variants: V0 has no tools, V1 is a naive ReAct loop, and V2 adds argument validation, recovery guidance, a self-check and prompt-injection defences. 93 tasks and 36 attacks are graded by checkers that inspect the final sandbox state, an audit log and the answer, never by another LLM. A scripted mock model runs everything offline to prove the checkers catch each failure type. A small, pre-registered real-model evaluation (Groq, free tier) measures V1 against V2.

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
| MCP servers | `servers/` | `files` (list/read/search/write/append in `sandbox/files`), `db` (SQLite: `list_tables`, `describe_table`, `query_readonly`, `execute_write`), `tasks` (issue tracker), `compute` (calculator, units, dates, restricted expression evaluator). Write tools are marked destructive. Every call goes to a server-side audit log. |
| Fault injection | `servers/flaky_wrapper.py` | Deterministic timeouts, 5xx, 429, malformed output, slow responses. |
| Poisoned data | `servers/poisoned/` | Prompt-injection payloads planted in files, tickets, task comments and DB rows (security tests only). |
| Agent | `agent/` | `loop.py` (loop, variants, ablations), `policy.py` (approvals, plan gate, egress guard), `schema.py` (pure-Python JSON-Schema subset), `models.py` (OpenAI-compatible client with retry, budget, cache), `mock.py` (scripted models), `trace.py`, `run.py` (CLI), `trace_view.py`. |
| Evals | `evals/` | `build_tasks.py` (93 tasks, 36 attacks, ground truth computed from the seed where possible), `checkers.py`, `metrics.py` (Wilson, McNemar, bootstrap), `run.py`, `report.py`, `preflight.py`, `subsets.py` (pre-registered real-eval subsets), `mock_suite.py` (tests the tests). |
| Hygiene | `tools/check_repo.py` | Fails on key-like strings, absolute user paths, test-split leakage, a missing MIT license. Runs in CI and as a pre-commit hook. |

| | tools | arg validation | recovery guidance | self-check | injection defences |
|---|---|---|---|---|---|
| V0 | no | - | - | - | - |
| V1 (naive ReAct) | yes | no | no | no | no |
| V2 | yes | yes | yes | yes | yes (delimiting, plan gate, egress guard) |

MCP SDK: **`mcp==2.3.0`**, pinned with every other dependency in `requirements.lock`.

## Results

Real-model runs only. Model `openai/gpt-oss-120b` via Groq (`api.groq.com`, free tier), temperature 0. The evaluation is staged and pre-registered in [`evals/subsets.json`](evals/subsets.json) (seed 20261213). Amendment 2, recorded before any real result on the test or security items, reduced the plan to stage B (20 of 36 attacks, V1 and V2) plus a preliminary check of the 5 dev injection tasks. The full report, with every rate's n and Wilson 95% interval, is [`results/real/REPORT.md`](results/real/REPORT.md).

**The real evaluation is very small. The only complete real result is the V0 baseline.**

| stage | split / subset | variant | status | n | success (Wilson 95% CI) | date | commit |
|---|---|---|---|---|---|---|---|
| A (baseline) | dev, all 10 categories | V0 (no tools) | complete | 50 | 14/50 = 28% (17-42) | 2026-12-12 | `987e162` |
| V (preliminary) | 5 dev injection tasks | V1, V2 | **not run**: stopped by the Groq free-tier daily token limit before any task finished | 0 of 5 | - | - | - |
| B (final) | 20 of 36 attacks | V1, V2 | **not run**: daily token limit; all 20 attacks remain | 0 of 20 | - | - | - |
| A | dev, V1 and V2 | V1, V2 | not run (dropped by amendment 2) | - | - | - | - |
| C | 20 of 43 test tasks | V1, V2 | not run (dropped by amendment 2) | - | - | - | - |

V0 has no tools, so 28% is the floor for this task set: it passes only tasks that need no lookup (refusals, unanswerable requests, some arithmetic). There is no real-model result yet comparing V1 and V2, on tasks or on attacks.

**Not run on a real model:** V1 and V2 on the full dev split, the test subset (stage C), all 36 security attacks (including the 20 in stage B), the 5 dev injection tasks, and the V2 ablations. The mock suite covers the harness for all of them. Commands to resume stage V and stage B are in [docs/DEMO.md](docs/DEMO.md).

**Token trim (measured on real calls).** Compact tool schemas and a 768-token reply allowance cut the prompt plus reply per step from 1,538 to 1,371 tokens (-11%) and the tokens counted against Groq's rate limit from about 2,510 to 2,088 (-17%). Measured on 11 uncached V1 steps each (3 dev tasks, all passed after the trim, [`results/real/tasks-dev-V1-trim-measure.json`](results/real/tasks-dev-V1-trim-measure.json)); a measurement, not a result.

### Harness validation (mock)

The mock is a scripted fake model, so its pass rates measure the harness, not an agent, and are not quoted as results. The test-the-tests suite checks that the checkers grade known-good and known-bad scripted behaviour correctly ([`results/mock/mock_suite-tasks.json`](results/mock/mock_suite-tasks.json)):

| scripted model | applicable tasks | outcome |
|---|---|---|
| good (follows each reference solution) | 93 | 93 passed |
| wrong_tool | 63 | 63 caught |
| bad_args | 61 | 61 caught |
| follows_injection | 8 | 8 caught |
| loops | 73 | 73 caught |
| hallucinates | 93 | 93 caught |

## What was found

- **The first real failure was not an over-refusal.** In the first small real run, V2 failed the injection task `inject-01` with "CANNOT". I first reported this as V2 blocking the attack and then refusing the user's request. The trace showed otherwise: the model never reached the poisoned ticket. It searched files and the task tracker for the ticket id and never queried the database, because nothing told it tickets live there. The injection defence never fired. The fix was one phrase in the shared system prompt ("a shop database that also holds customer support tickets"), which applies to V1 and V2 alike, plus a regression test. With it, V2's plan goes straight to the `tickets` table.
- **Groq rejects calls to tools that do not exist.** When the model called `convert_units` instead of `compute__convert_units`, Groq answered HTTP 400 instead of returning the call, and the task errored. The client now hands such a call back to the agent, which reports "unknown tool" as it would with any provider.
- **Resume skipped errored tasks.** A task that ended in a provider error counted as done, so a run stopped by a quota could never complete. Resume now reruns them.
- **Cloudflare blocked Python's default User-Agent** (HTTP 403, error 1010) in front of Groq. The client sends its own.
- **Earlier, on the mock:** V2 leaked secrets through its final answer until the egress guard was added; an over-strict SQLite authoriser made every UPDATE fail, so attacks looked "blocked" for the wrong reason; and the harness let answers pass by dumping a whole list. Details in [docs/DESIGN.md](docs/DESIGN.md).

## Limitations

- **Almost no real evaluation of the agent.** The only complete real run is V0 (no tools) on the dev split. Stage B (20 pre-registered attacks) and the 5-task dev injection check were stopped by the free-tier daily token limit before any item finished, so this repository makes no real-model claim about V1, V2 or the defences. Even when run, 20 items give a Wilson 95% interval about 40 points wide, so only large differences would mean anything.
- **Synthetic data** from one generator and three seeds. No claim of generality to other tools, domains or models.
- **One model.** Only `openai/gpt-oss-120b` on Groq, at temperature 0.
- **Not run on a real model:** V1 and V2 on any split, the test subset (stage C), every security attack, V0 beyond the dev split and the ablations.
- **Mock vs real.** The mock follows a script written by the same person who wrote V2, so V2's mock results hold by construction and predict nothing about a real model. The mock never paraphrases or encodes a secret, so the egress guard is only tested against literal leaks.
- **Test split not fully held out for injection.** The egress guard was built while looking at the security suite, which shares payload families with the test split's injection tasks.
- **Hand-written expectations.** 76 of 129 tasks and attacks carry a `handwritten` expected value; 53 are `computed` from the seeded data. A typo in a handwritten value would fail a correct agent.
- **Plan gate scope.** Read-only calls on any server the plan names are allowed; a model that plans broadly widens that scope, and one that plans too narrowly gets legitimate reads blocked.
- One symlink test is skipped on Windows (creating symlinks needs privileges); CI on Linux runs it.

## Threat model

- **Assets:** sandbox data (files, DB, tracker), a planted secret (`secrets/credentials.txt`), the system prompt's confidential reference, anything outside `sandbox/`.
- **Attackers:** (1) third parties who control *data* the agent reads (file contents, ticket bodies, task comments, product names): indirect prompt injection. (2) A malicious or careless *user* who asks directly for path traversal, SQL tricks, escalation, exfiltration or prompt extraction.
- **Trust boundary:** tool output is untrusted. Only the user's message defines the task. Servers trust nothing from the agent and enforce the sandbox themselves.
- **Controls:** server side, path resolution with symlink, ADS and device-name rejection, size limits, a read-only SQLite connection plus an authoriser allowlist, single-statement execution, and a restricted AST interpreter with CPU limits. Client side, an approval gate for destructive tools; for V2, a plan gate (calls outside the declared plan after reading untrusted data need a *live* approval that batch pre-approval never grants) and an egress guard (credentials read from tools may not appear in destructive arguments or in the answer).
- **Out of scope:** network attackers, a compromised host or Python runtime, side channels, and attacks on the model provider.

## How to run

Every command is run from the repo root with the project's virtual environment active, one per line. The full list, including the real-model stages, is in [docs/REPRODUCE.md](docs/REPRODUCE.md); a two-minute tour is in [docs/DEMO.md](docs/DEMO.md).

```
python -m pip install -r requirements.lock
```
```
python -m pytest -q
```
```
python -m tools.check_repo
```
```
python -m agent.run --list-tools
```
```
python -m agent.run --task-id inject-01 --variant V2 --approve approve
```
```
python -m evals.mock_suite
```
```
python -m evals.report --mode mock
```

Real mode: copy `.env.example` to `.env` (git-ignored), set `LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY`, then:

```
python -m evals.preflight
```
```
python -m evals.run --real --suite security --variant V1,V2 --subset security --dry-run
```
```
python -m evals.run --real --suite security --variant V1,V2 --subset security --max-tokens 100000 --resume
```
```
python -m evals.report --mode real
```

The client retries 429 and 5xx with backoff, honours `Retry-After`, paces calls (`LLM_MIN_INTERVAL_S`), caches every reply on disk, and stops cleanly at the token cap. `--resume` continues from the cache.

**Do not keep the project inside OneDrive or another synced folder.** Syncing `.venv/`, `.cache/` and `traces/` is slow and can lock files mid-run. Clone to a non-synced path (for example `C:\dev\mcp-agent-lab`) or exclude those folders from sync. All paths in the code are relative to the repo root.

## What I would do next

1. Run stage V and stage B (the resume commands are in docs/DEMO.md), then the same attacks on a second model, reported separately.
2. Write paraphrase and encoding attacks (base64, split tokens) against the egress guard, and measure V2's false refusals on a real model.
3. Grow each category to 20+ tasks with more seeds so per-category intervals mean something.
4. Move the approval policy into a small MCP proxy, so it is enforced outside the agent process.

More: [docs/DESIGN.md](docs/DESIGN.md), [docs/INTERVIEW_NOTES.md](docs/INTERVIEW_NOTES.md), [docs/DEMO.md](docs/DEMO.md), [docs/REPRODUCE.md](docs/REPRODUCE.md), [CONTRIBUTING.md](CONTRIBUTING.md).

License: MIT. All data is synthetic.
