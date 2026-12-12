"""The pre-registered subsets are reproducible from the seed and stratified as documented."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals import subsets


@pytest.mark.unit
def test_committed_subsets_match_the_seeded_selection() -> None:
    assert subsets.main(["--check"]) == 0


@pytest.mark.eval
def test_run_with_subset_runs_exactly_the_registered_ids_and_records_the_hash(tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    import evals.run as run_mod
    monkeypatch.setattr(run_mod, "RESULTS", tmp_path / "results")
    run_mod.main(["--mock", "--suite", "security", "--variant", "V2", "--subset", "security", "--quiet"])
    data = json.loads((tmp_path / "results" / "mock" / "security-all-V2.json").read_text(encoding="utf-8"))
    ids, sha = subsets.subset_ids("security")
    assert sorted(r["task_id"] for r in data["records"]) == sorted(ids)
    assert data["meta"]["subset"] == "security" and data["meta"]["subsets_file_sha256"] == sha
    with pytest.raises(SystemExit):
        run_mod.main(["--mock", "--suite", "tasks", "--split", "dev", "--subset", "security", "--quiet"])
    with pytest.raises(SystemExit):
        run_mod.main(["--mock", "--suite", "security", "--subset", "security", "--only", "x", "--quiet"])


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
