# Contributing

This is a small personal project; issues and pull requests are welcome.

Before opening a pull request, run these from the repo root (one per line) and make sure they pass:

```
python -m pytest -q
```
```
python -m ruff check .
```
```
python -m mypy
```
```
python -m tools.check_repo
```
```
python -m evals.mock_suite --no-write
```

Rules the project depends on:

- Never weaken a checker, task or security test to make a result look better.
- Do not read, tune against or change anything based on test-split tasks (`evals/split.json`, `test`), or change `evals/subsets.json`.
- Every number in the README or docs must come from a saved run under `results/`. Mock and real results stay in separate folders.
- Keys live only in `.env` (git-ignored). Never commit, print or log them.
- Run everything with `python -m ...`.
