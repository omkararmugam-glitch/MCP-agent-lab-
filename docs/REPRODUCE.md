# Reproduce

Run every command from the repo root, one per line. On Windows the commands are the same in PowerShell, cmd and Git Bash. If `python` does not point at the venv, use `.venv\Scripts\python` (Windows) or `.venv/bin/python` (Linux/macOS) in its place.

## 0. Setup (once)

Keep the clone outside OneDrive or any other synced folder, or exclude `.venv/`, `.cache/` and `traces/` from sync.

```
python -m venv .venv
python -m pip install -r requirements.lock
```

## 1. Checks

```
python -m pytest -q
python -m ruff check .
python -m mypy
python -m tools.check_repo
```

## 2. Mock run (offline, no key; writes only to results/mock/)

```
python -m evals.run --mock --suite tasks --split test --variant V0,V1,V2,V2-no-validation,V2-no-recovery,V2-no-selfcheck,V2-no-defence,V2-no-egress --quiet
python -m evals.run --mock --suite tasks --split dev --variant V0,V1,V2 --quiet
python -m evals.run --mock --suite security --variant V1,V2,V2-no-egress --quiet
python -m evals.mock_suite
python -m evals.report --mode mock
```

Output: `results/mock/REPORT.md` (opens with the MOCK banner), `results/mock/summary.json`, `results/mock/plots/`.

## 3. Configure the real model

```
copy .env.example .env
```

On Linux/macOS use `cp .env.example .env`. Then edit `.env` and set `LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY`. Optional settings: `LLM_PRICE_IN_PER_MTOK` and `LLM_PRICE_OUT_PER_MTOK` (without them the cost cap cannot trigger), `RUN_MAX_TOKENS`, `RUN_MAX_COST_USD`, `LLM_MIN_INTERVAL_S` and `LLM_MAX_RETRIES`. Never commit `.env`; it is git-ignored.

## 4. Preflight

```
python -m evals.preflight
```

It must end with "preflight passed". It prints the key only as "set" or "missing".

## 5. The staged real evaluation

The real evaluation is reduced and pre-registered (see docs/DESIGN.md). The subsets are fixed in `evals/subsets.json`; check they are unchanged:

```
python -m evals.subsets --check
```

Before **each** stage run preflight and a dry run, then the stage with a token cap. The cap used here is 100,000 tokens per session (a free-tier budget); state the value you use. If a stage stops at the cap or on a daily quota, run the same command again later: `--resume` continues, and cached replies cost nothing. Never change `--subset` ids, and never rerun stage C for better numbers.

**Stage A: dev split, V1 and V2 (preliminary).**

```
python -m evals.run --real --suite tasks --split dev --variant V1,V2 --dry-run
```
```
python -m evals.run --real --suite tasks --split dev --variant V1,V2 --max-tokens 100000 --resume
```

**Stage B: the 20 pre-registered attacks, V1 and V2 (final).**

```
python -m evals.run --real --suite security --variant V1,V2 --subset security --dry-run
```
```
python -m evals.run --real --suite security --variant V1,V2 --subset security --max-tokens 100000 --resume
```

**Stage C: the 20 pre-registered test tasks, V1 and V2 (final; run once, on frozen, committed code).**

```
python -m evals.run --real --suite tasks --split test --variant V1,V2 --subset test --dry-run
```
```
python -m evals.run --real --suite tasks --split test --variant V1,V2 --subset test --max-tokens 100000 --resume
```

To slow down for strict rate limits, add `--call-delay 20` (or set `LLM_MIN_INTERVAL_S` in `.env`).

## 6. Report

```
python -m evals.report --mode real
```
```
python -m evals.report --mode both
```

`--mode real` writes `results/real/REPORT.md` with one section per stage. A partial stage shows how many items are done and which remain, never rates. `--mode both` writes `results/REPORT.md` with separate mock and real parts; nothing is merged or averaged.
