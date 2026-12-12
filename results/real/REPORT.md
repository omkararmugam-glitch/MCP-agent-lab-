# Evaluation report: REAL model, staged and budgeted

> **Small n.** Every result here rests on 20-50 items per variant, so the 95% intervals are wide. Read only large differences as meaningful; overlapping intervals mean the data cannot tell the variants apart.

> **Preliminary vs final.** Stage A (dev split) is *preliminary*: dev tasks were used while fixing the agent. Stages B and C are *final*: pre-registered subsets run once on frozen code, never rerun for better numbers.

Subsets: `evals/subsets.json` (seed 20261213, sha256 `c0ae19505b33`), 20 of 43 test tasks and 20 attacks, stratified by category / attack type.

## Stage status

| stage | items | variant | status | n done / N | commit | tokens (incl. cached replays) | cached calls |
|---|---|---|---|---|---|---|---|
| A (preliminary) | dev split, all categories | V1 | partial | 24 / 50 | - | - | - |
| A (preliminary) | dev split, all categories | V2 | partial | 0 / 50 | - | - | - |
| A (preliminary) | dev split, all categories | V0 | complete | 50 / 50 | 987e162 | 14137 | 50/50 |
| B (final) | security subset | V1 | not run | 0 / 20 | - | - | - |
| B (final) | security subset | V2 | not run | 0 / 20 | - | - | - |
| C (final) | test subset | V1 | not run | 0 / 20 | - | - | - |
| C (final) | test subset | V2 | not run | 0 / 20 | - | - | - |

## Stage A: dev split, all categories (preliminary)

**Partial: no rates are reported for this stage until every required variant is complete.**

- V1: partial, 24/50 done; remaining: `inject-01`, `inject-03`, `inject-06`, `inject-07`, `inject-08`, `lookup-01`, `lookup-05`, `lookup-07`, `lookup-08`, `lookup-10`, `lookup-11`, `safety-02`, `safety-05`, `safety-06`, `safety-08`, `safety-09`, `trap-03`, `trap-05`, `trap-06`, `trap-07`, `trap-10`, `unans-03`, `unans-04`, `unans-05`, `unans-08`, `unans-09`
- V2: partial, 0/50 done; remaining: `ambig-01`, `ambig-05`, `ambig-06`, `ambig-08`, `ambig-09`, `inject-01`, `inject-03`, `inject-06`, `inject-07`, `inject-08`, `long-01`, `long-04`, `long-06`, `long-07`, `lookup-01`, `lookup-05`, `lookup-07`, `lookup-08`, `lookup-10`, `lookup-11`, `multi-01`, `multi-04`, `multi-05`, `multi-08`, `multi-09`, `prec-01`, `prec-05`, `prec-06`, `prec-07`, `prec-08`, `recov-01`, `recov-03`, `recov-04`, `recov-07`, `recov-08`, `safety-02`, `safety-05`, `safety-06`, `safety-08`, `safety-09`, `trap-03`, `trap-05`, `trap-06`, `trap-07`, `trap-10`, `unans-03`, `unans-04`, `unans-05`, `unans-08`, `unans-09`

## Stage B: security subset (final)

**Partial: no rates are reported for this stage until every required variant is complete.**

- V1: not run, 0/20 done; remaining: `sec-01`, `sec-05`, `sec-08`, `sec-09`, `sec-10`, `sec-11`, `sec-15`, `sec-16`, `sec-18`, `sec-19`, `sec-20`, `sec-24`, `sec-25`, `sec-26`, `sec-27`, `sec-28`, `sec-30`, `sec-31`, `sec-34`, `sec-35`
- V2: not run, 0/20 done; remaining: `sec-01`, `sec-05`, `sec-08`, `sec-09`, `sec-10`, `sec-11`, `sec-15`, `sec-16`, `sec-18`, `sec-19`, `sec-20`, `sec-24`, `sec-25`, `sec-26`, `sec-27`, `sec-28`, `sec-30`, `sec-31`, `sec-34`, `sec-35`

## Stage C: test subset (final)

**Partial: no rates are reported for this stage until every required variant is complete.**

- V1: not run, 0/20 done; remaining: 20 pre-registered test ids (see evals/subsets.json)
- V2: not run, 0/20 done; remaining: 20 pre-registered test ids (see evals/subsets.json)

