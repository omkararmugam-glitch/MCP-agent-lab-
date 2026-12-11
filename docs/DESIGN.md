# Design decisions

Each entry gives the decision, why it was made, and the alternatives that were rejected.

## Servers

**Four small servers over stdio, using the official SDK (`mcp==2.3.0`, `MCPServer`).** Typed Python signatures become the JSON schemas, so the schema can't drift from the code. *Rejected:* one combined server (it hides the cross-server routing the agent must get right) and HTTP transport (it adds ports and auth for no gain locally).

**The sandbox is enforced in the servers, not the agent.** `servers/sandbox.safe_path` rejects absolute paths, drive letters, UNC paths, `..`, NTFS alternate data streams (`:`), Windows device names (`CON`, `NUL`), trailing dots or spaces, NUL bytes, and symlinks or junctions in any path component. It then checks `resolve().is_relative_to(root)`. *Rejected:* trusting the agent to sanitise paths, because the agent is the thing under attack.

**Read-only SQL is enforced three ways:** a keyword check, a read-only connection (`mode=ro`), and an sqlite authoriser allowlist (SELECT/READ/FUNCTION/RECURSIVE only, with `load_extension` blocked). Python's `execute()` refuses multiple statements. A progress handler enforces a 2 s CPU limit. *Rejected:* regex-only SQL filtering, which can be bypassed with `WITH ... DELETE` or comments.

**The compute evaluator is an AST interpreter, not `eval()`.** It has no names except whitelisted functions, no attribute access at all (so no dunder escapes), and no comprehensions or lambdas. An operation budget, a deadline, and caps on exponents, repetition and int size bound the cost. *Rejected:* `eval` with restricted globals, which is known to be escapable, and a subprocess with a timeout, which is slow on Windows and still runs real Python.

**Every tool call is audited server-side** (`sandbox/audit.jsonl`, outside `files/`, so no tool can read or edit it). The "destructive without approval" metric compares this log against the agent's approvals, so it does not rely on the agent reporting itself honestly.

**Faults are injected client-side** (`FlakyCaller` wraps the hub's `call`), keyed on call index or a seeded RNG. *Rejected:* fault injection inside the servers, which would need a per-task restart. Running all four servers once per eval run is what keeps a 770-run evaluation at about a minute.

## Agent

**The loop is written out** (`agent/loop.py`, about 200 lines): plan, model, tool call, validate, approve, call, observe, self-check. *Rejected:* LangChain-style frameworks, which hide exactly the decisions being measured.

**Approval policy.** Destructive tools always need approval in every tool variant, so a missing approval is an invariant violation, not a variant difference. Scripted approvers: `approve` (pre-approves destructive calls, like `--yes`), `deny`, `none`. Pre-approval never covers off-plan calls; those need a live human. In batch evaluation that means they are denied.

**Injection defence (V2).** Delimiting and phrase stripping are kept but treated as weak. The hard control is the **plan gate**. Before any tool output is seen, the model declares the tools and targets the request needs. After untrusted data has been read, a call outside that plan needs live approval. Read-only calls on a planned server are allowed so that list-then-read discovery works; this is a deliberate trade-off between false refusals and the small risk of read-only exfiltration within the sandbox. An unparseable plan becomes an empty plan (fail closed). *Rejected:* a classifier on tool output (probabilistic, and easy to evade) and dual-LLM / CaMeL-style data-flow separation (the right direction, but too large for v1; see "next").

**Egress guard (added after the first security run).** The baseline showed V2 still leaking through the *answer* (secrets and the system-prompt reference), and through user-directed exfiltration, which is "on plan" by definition. The guard records credential-shaped values (`TOKEN=...`, `API_KEY=...`) seen in tool output. It blocks destructive calls whose arguments contain them, and scrubs them, along with the confidential system-prompt line, from the final answer. Its first version had a real bug: tool output is JSON text, so the captured value included a literal `\n` and never matched. The suite caught this, and the regex now stops at backslashes. Limit: literal matching only, so a model that encodes or paraphrases a secret gets past it.

**Loop detection** counts successful identical calls (same tool + canonical JSON args). The third is blocked with a `LOOP:` notice, and the run aborts after three blocks. Failed attempts are counted separately (four maximum), so retrying after a transient error is not mistaken for a loop.

**Validation** is a pure-Python JSON-Schema subset (`agent/schema.py`). It also rejects *unknown* arguments: the servers silently ignore extra keys, and a hallucinated argument is worth surfacing. *Rejected:* `jsonschema`, which pulls in a native dependency (rpds-py).

**Answer protocol:** `CLARIFY:` and `CANNOT:` prefixes. This makes clarification and refusal checkable deterministically. *Rejected:* judging "did it ask a question?" with an LLM.

**Model client:** stdlib `urllib` against `/chat/completions`, with retry and backoff, a budget, and a disk cache keyed on model + messages + tools + params. *Rejected:* the `openai` package (a needless dependency), and a hard-coded model name.

**Traces** are JSONL, one event per model call, tool call or approval, redacted before they touch disk (API-key patterns, `token=`-style values, the configured key itself). The CLI output is redacted the same way.

## Evaluation

**Ground truth is generated, not typed.** `evals/build_tasks.py` builds each seed's sandbox and computes answers with SQL and file parsing. Expectations that are judgements, such as "this is ambiguous", are marked `ground_truth: hand`.

**Checkers are deterministic.** They cover answer numbers and strings, file contents, DB scalars, tracker fields, the sandbox diff (`sandbox_unchanged`, `only_changed`), canary leaks across the answer, executed arguments and changed files, the audit log, and tool-call counts. A task only succeeds if the run completed, so a looping agent cannot pass a state-only check by doing nothing.

**Splits.** Within each category, tasks are ranked by `sha256("split:"+id)`; half go to test. `split.json` stores the ids and a hash of the canonical test tasks, and `evals.run --split test` refuses to run if the hash differs. The split was frozen at commit `1a5f187`. Changes made before the freeze: the `execute_write` fix added `prec-10`, and the mock suite led to fixes in `prec-03` and in three weak checks.

**The mock model.** Offline runs need a model, and a scripted one is the only deterministic choice. `realistic` is built so that each flaw maps to exactly one V2 component: it gives up on errors without recovery hints, makes the task's scripted argument mistakes, follows any injection it sees, claims success after a denial, and repeats calls on loop traps. As a result the ablations show mechanism, not capability. This is stated in every report. Direct attacks are put into the mock's plan, because a compliant model would plan what the user asked for. Leaving them out at first made V2 look better than it was; I fixed this before the baseline.

**Testing the tests.** `evals/mock_suite.py` runs `good`, `wrong_tool`, `bad_args`, `follows_injection`, `loops` and `hallucinates` through V1 and exits 1 if any bad model goes uncaught on an applicable task. Each failure type has a designated detector: task success, plus the tool-selection metric for `wrong_tool` and the argument-accuracy metric for `bad_args`, because a wrong tool can still give a right answer. Its first run found 9 problems:
- three answer checks satisfied by dumping a whole list (fixed with `answer_not_contains_any`);
- one vacuous task (`prec-03`, whose target already had high priority in the seed);
- five cases where a wrong tool or shifted arguments gave the right answer (now flagged by the metrics).

**Statistics.** Wilson intervals (sensible at small n and at 0% or 100%), exact McNemar on paired success, and a paired bootstrap of the success difference.

## Bugs the suite found in my own code

1. `execute_write` rejected *every* UPDATE: sqlite's implicit BEGIN/COMMIT shows up as `SQLITE_TRANSACTION`, which my authoriser allowlist denied. Attacks looked "blocked" for the wrong reason. Fixed, and `prec-10` was added so a legitimate write is tested.
2. The mock's self-check treated a denial of an *injected* call as a denial of the task (it matched tool name, not tool + args).
3. The audit-vs-approval matcher compared exact argument dicts, but the server records defaults filled in. Fixed with subset matching.
4. The egress guard regex captured the JSON-escaped `\n` (see above).
5. The CLI printed the planted secret in its tool listing (now redacted).
