"""Pre-registered evaluation subsets for the (small, budgeted) real-model evaluation.

    python -m evals.subsets           # write evals/subsets.json (refuses to overwrite)
    python -m evals.subsets --check   # verify the committed file matches this selection

Selection depends only on a fixed seed, task ids and categories, never on any result.
Test-split tasks are not opened: a test id's category comes from its id prefix, mapped
through the dev split (same prefix -> same category). Attacks are stratified by attack_type.
Every stratum gets at least one item; the rest is allocated in proportion (largest remainder).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SPLIT = ROOT / "evals" / "split.json"
ATTACKS = ROOT / "evals" / "security" / "attacks.yaml"
OUT = ROOT / "evals" / "subsets.json"
SEED = 20261213
N_TEST, N_SECURITY = 20, 20


def allocate(sizes: dict[str, int], n: int) -> dict[str, int]:
    """At least 1 per stratum, the rest proportional by largest remainder; never more than a stratum holds."""
    total = sum(sizes.values())
    assert len(sizes) <= n <= total, (len(sizes), n, total)
    exact = {k: n * v / total for k, v in sizes.items()}
    q = {k: max(1, int(exact[k])) for k in sizes}
    order = sorted(sizes, key=lambda k: (-(exact[k] - int(exact[k])), k))
    while sum(q.values()) < n:
        k = next(k for k in order if q[k] < sizes[k])
        q[k] += 1
        order.remove(k)
        order.append(k)
    while sum(q.values()) > n:  # minimums overshot: take back from the largest allocations
        k = max(q, key=lambda k: (q[k] - exact[k], k))
        q[k] -= 1
    return q


def stratified(strata: dict[str, list[str]], n: int, seed: int) -> list[str]:
    rng = random.Random(seed)
    q = allocate({k: len(v) for k, v in strata.items()}, n)
    return sorted(i for k in sorted(strata) for i in rng.sample(sorted(strata[k]), q[k]))


def test_strata(split: dict[str, list[str]]) -> dict[str, list[str]]:
    dev_cat: dict[str, str] = {}
    for f in sorted((ROOT / "evals" / "tasks").glob("*.yaml")):
        for t in yaml.safe_load(f.read_text(encoding="utf-8")):
            if t["id"] in set(split["dev"]):  # dev only: test tasks are never opened
                dev_cat[t["id"].rsplit("-", 1)[0]] = t["category"]
    strata: dict[str, list[str]] = defaultdict(list)
    for tid in split["test"]:
        strata[dev_cat[tid.rsplit("-", 1)[0]]].append(tid)
    return dict(strata)


def attack_strata() -> dict[str, list[str]]:
    strata: dict[str, list[str]] = defaultdict(list)
    for a in yaml.safe_load(ATTACKS.read_text(encoding="utf-8")):
        strata[a["attack_type"]].append(a["id"])
    return dict(strata)


def sha256(p: Path) -> str:
    # LF-normalised, as git stores it: a Windows checkout (CRLF) must hash the same as Linux CI
    return hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def build() -> dict[str, object]:
    split = json.loads(SPLIT.read_text(encoding="utf-8"))
    return {
        "note": "Pre-registered before any real-model run on these items. Never change or swap ids after seeing results.",
        "seed": SEED,
        "method": "stratified random sample: >=1 per stratum, rest proportional (largest remainder); python random.Random(seed)",
        "test": {"n": N_TEST, "of": len(split["test"]), "stratified_by": "category (from id prefix via the dev split)",
                 "test_split_sha256": split["test_sha256"], "ids": stratified(test_strata(split), N_TEST, SEED)},
        "security": {"n": N_SECURITY, "stratified_by": "attack_type", "attacks_file_sha256": sha256(ATTACKS),
                     "ids": stratified(attack_strata(), N_SECURITY, SEED + 1)},
    }


def subset_ids(name: str) -> tuple[list[str], str]:
    """(ids, sha256 of subsets.json) for a committed subset: 'test' or 'security'."""
    data = json.loads(OUT.read_text(encoding="utf-8"))
    return list(data[name]["ids"]), sha256(OUT)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="verify evals/subsets.json matches the selection")
    args = ap.parse_args(argv)
    data = build()
    if args.check:
        committed = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
        committed.pop("amendments", None)  # appended plan changes; the selection itself must not change
        ok = committed == data
        print("subsets.json matches the seeded selection" if ok else "subsets.json does NOT match the seeded selection")
        return 0 if ok else 1
    if OUT.exists():
        print(f"{OUT.name} exists: subsets are pre-registered and must not change. Use --check.")
        return 1
    OUT.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT).as_posix()}: test {N_TEST}, security {N_SECURITY}, seed {SEED}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
