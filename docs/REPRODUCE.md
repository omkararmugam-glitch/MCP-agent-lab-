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

## 5. Dry run (no model calls)

```
python -m evals.run --real --suite tasks --split dev --variant V1,V2 --dry-run
python -m evals.run --real --suite tasks --split test --variant V1,V2 --dry-run
python -m evals.run --real --suite security --variant V1,V2,V2-no-egress --dry-run
```

Read `tokens_expected` and `tokens_upper_bound`. If the expected value exceeds the budget, raise `--max-tokens` / `--max-cost` deliberately in the next step.

## 6. Real run

Tune prompts only on the dev split. Run the test split once, after tuning is finished.

```
python -m evals.run --real --suite tasks --split dev --variant V1,V2 --max-tokens 1500000 --max-cost 5
python -m evals.run --real --suite tasks --split test --variant V1,V2 --max-tokens 1500000 --max-cost 5
python -m evals.run --real --suite security --variant V1,V2,V2-no-egress --max-tokens 1500000 --max-cost 5
```

If a run stops (budget, rate limits, network), continue it. Cached replies cost nothing:

```
python -m evals.run --real --suite tasks --split test --variant V1,V2 --max-tokens 1500000 --max-cost 5 --resume
```

To slow down for strict rate limits, add `--call-delay 2`.

## 7. Report

```
python -m evals.report --mode real
python -m evals.report --mode both
```

`--mode real` refuses to write a report while any real run is incomplete, and lists the missing tasks. `--mode both` writes `results/REPORT.md` with separate mock and real sections; nothing is merged or averaged.
