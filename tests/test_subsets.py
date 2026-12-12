"""The pre-registered subsets are reproducible from the seed and stratified as documented."""

from __future__ import annotations

import pytest

from evals import subsets


@pytest.mark.unit
def test_committed_subsets_match_the_seeded_selection() -> None:
    assert subsets.main(["--check"]) == 0


@pytest.mark.unit
def test_allocation_covers_every_stratum_and_sums_to_n() -> None:
    q = subsets.allocate({"a": 8, "b": 7, "c": 1, "d": 1, "e": 3}, 10)
    assert sum(q.values()) == 10 and all(v >= 1 for v in q.values())
    assert q["a"] >= q["b"] >= q["e"] >= q["c"]
    assert subsets.allocate({"x": 5, "y": 4}, 9) == {"x": 5, "y": 4}


@pytest.mark.unit
def test_selection_is_deterministic_and_within_strata() -> None:
    strata = {"a": [f"a-{i}" for i in range(6)], "b": [f"b-{i}" for i in range(3)]}
    one, two = subsets.stratified(strata, 4, 7), subsets.stratified(strata, 4, 7)
    assert one == two and len(set(one)) == 4 and set(one) <= set(strata["a"] + strata["b"])
