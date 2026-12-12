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


@pytest.mark.eval
def test_staged_report_rates_only_complete_stages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import evals.run as run_mod
    from evals import report
    monkeypatch.setattr(run_mod, "RESULTS", tmp_path)
    run_mod.main(["--mock", "--suite", "security", "--variant", "V1,V2", "--subset", "security", "--quiet"])
    (tmp_path / "real").mkdir()
    for v in ("V1", "V2"):  # pose as a finished real stage B; the report only reads files
        d = json.loads((tmp_path / "mock" / f"security-all-{v}.json").read_text(encoding="utf-8"))
        d["meta"]["mode"] = "real"
        (tmp_path / "real" / f"security-all-{v}.json").write_text(json.dumps(d), encoding="utf-8")
    part = tmp_path / "real" / "partial" / "tasks-dev-V1-verify.jsonl"  # stage V (requires V1 and V2): V1 in progress
    part.parent.mkdir()
    part.write_text(json.dumps({"mode": "real"}) + "\n" + json.dumps({"task_id": "inject-01", "outcome": "completed"}) + "\n",
                    encoding="utf-8")
    ok, md = report.write_real_staged(root=tmp_path)
    stage_v, stage_b = md.split("## Stage V")[1].split("## Stage B")[0], md.split("## Stage B")[1].split("## Stage C")[0]
    assert ok and report.SMALL_N_BANNER in md
    assert "Partial: no rates" in stage_v and "1/5 done" in stage_v and "CI" not in stage_v
    assert "Not run" in md.split("## Stage C")[1]  # dropped by amendment 2
    assert "Partial" not in stage_b and "task completion under attack" in stage_b and "(20 attacks" in stage_b
    assert "test subset" in md and not any(i in md for i in subsets.subset_ids("test")[0])  # test ids never listed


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
