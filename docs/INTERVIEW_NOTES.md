# Interview notes: mcp-agent-lab in plain language

## What it is
A small agent that can only act through four tool servers (files, a shop database, an issue tracker, a calculator). It comes with a test suite that checks *what actually happened*, meaning the final files, database rows and answer, instead of asking another AI whether the result looks right.

## Key decisions
- **I wrote the loop myself.** Every safety decision (validate, ask for approval, block, retry) is a visible line of code that can be tested.
- **The servers enforce the sandbox, not the agent.** The agent is what attackers try to trick, so it can't be the last line of defence.
- **Destructive actions always go through an approval gate.** In tests a scripted "user" approves, denies or isn't there.
- **The injection defence doesn't rely on spotting bad text.** The agent writes down its plan before it reads any data. Afterwards, anything outside that plan needs a live human. Wrapping and filtering tool output is kept, but treated as weak.
- **Ground truth is computed by a script where possible.** It comes from seeded synthetic data, and every task says whether its expected value was computed by code (53) or typed by hand (76, mostly judgements such as "this request is ambiguous").
- **I tested the tests.** Deliberately bad fake models (wrong tool, wrong arguments, follows injections, loops, makes things up) must each be caught. The harness fails if one gets through.

## Trade-offs
- **Plan gate strictness vs usefulness.** Read-only calls on any server named in the plan are allowed, so normal look-ups work, at a small cost in what the gate can catch.
- **Scripted mock vs a real model.** It's deterministic, free and CI-friendly, but it can only show that mechanisms work, not how good a real model is. Every report says so.
- **Pure Python vs convenience.** I wrote my own schema validator, used stdlib HTTP and hand-written SVG plots, and used a non-compiled mypy. A compiled mypy DLL was in fact blocked by Windows Application Control on this machine.
- **Small task set** (93 tasks + 36 attacks; the frozen test split has 43). It's honest and readable, but per-category confidence intervals are wide.

## Failure cases worth talking about
- **V1 follows injected instructions.** In the scripted demo, a poisoned support ticket makes it close an unrelated task. V2's plan gate denies those calls (see docs/DEMO.md).
- **My first V2 still leaked secrets through its final answer.** Against the *scripted* attacker, 6 of 36 attacks succeeded without the egress guard (mock, Wilson 95% CI 8-32%; reproducible as the `V2-no-egress` run) and 0 of 36 with it (CI 0-10%). Even that guard had a bug: JSON escaping stopped the secret from matching. I built the guard while looking at those attacks, so the 0 is not a held-out number, and a scripted attacker hitting 0% says nothing about real attackers.
- **A bug looked like a defence.** Every database UPDATE was failing because of an over-strict SQLite authoriser, so attacks looked "blocked". The suite exposed it.
- **The test harness was too lenient at first.** It found answers that passed by dumping a whole list, and a task that was already "done" before the agent started.
- **What's still unmeasured:** real-model success, false-refusal rates under the plan gate, and paraphrased or encoded exfiltration. No real model has been run.
