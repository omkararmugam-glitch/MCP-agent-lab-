"""Guards for honest reporting: mock/real separation, report banner, sandbox reset, real-run
readiness (preflight, budget, dry run, resume, retries) and repo hygiene."""

from __future__ import annotations

import asyncio
import http.server
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import evals.run as run_mod
from agent.mcp_client import MCPHub
from agent.mock import Script, ScriptedModel
from agent.models import OpenAICompatModel
from evals import preflight, report
from evals.build_tasks import canonical_hash
from evals.run import load_tasks, reset_sandbox, run_task, seed_snapshot, state_hash, write_result
from servers.seed import build_sandbox
from tools import check_repo

ROOT = Path(__file__).resolve().parent.parent
FAKE_KEY = "sk-unit" + "testfaketestfaketestfake"  # split so the literal is not one key-like token


# ---------- fake OpenAI-compatible server ----------

class FakeLLM:
    def __init__(self, fail_first: int = 0, tokens: int = 50) -> None:
        self.fail_first, self.tokens, self.requests, self.auth = fail_first, tokens, 0, []

    def handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        state = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                state.requests += 1
                state.auth.append(self.headers.get("Authorization", ""))
                if state.requests <= state.fail_first:
                    self.send_response(429)
                    self.send_header("Retry-After", "0")
                    self.end_headers()
                    self.wfile.write(b'{"error":"rate limited"}')
                    return
                body = {"choices": [{"message": {"content": "CANNOT: test reply"}}],
                        "usage": {"prompt_tokens": state.tokens - 5, "completion_tokens": 5}}
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a: Any) -> None:
                pass

        return H


@pytest.fixture
def fake_llm(request: pytest.FixtureRequest) -> Iterator[tuple[FakeLLM, str]]:
    llm = FakeLLM(**getattr(request, "param", {}))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), llm.handler())
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield llm, f"http://127.0.0.1:{srv.server_address[1]}/v1"
    srv.shutdown()


def _hub(sandbox: Path, fn: Any) -> Any:
    async def go() -> Any:
        async with MCPHub(sandbox) as hub:
            return await fn(hub)

    return asyncio.run(go())


def _task(tid: str) -> dict[str, Any]:
    return next(t for t in load_tasks("tasks") if t["id"] == tid)


# ---------- mock / real separation ----------

@pytest.mark.unit
def test_mock_and_real_results_never_share_a_path(tmp_path: Path) -> None:
    mock = write_result("mock", "x.json", {"meta": {"mode": "mock"}, "records": []}, root=tmp_path)
    real = write_result("real", "x.json", {"meta": {"mode": "real"}, "records": []}, root=tmp_path)
    assert mock.parent.name == "mock" and real.parent.name == "real" and mock != real
    with pytest.raises(ValueError):  # payload mode must match the folder
        write_result("real", "y.json", {"meta": {"mode": "mock"}, "records": []}, root=tmp_path)
    with pytest.raises(ValueError):  # no path tricks
        write_result("real", "../mock/z.json", {"meta": {"mode": "real"}, "records": []}, root=tmp_path)
    (tmp_path / "real" / "w.json").write_text(json.dumps({"meta": {"mode": "mock"}}), encoding="utf-8")
    with pytest.raises(ValueError):  # never overwrite a file of the other mode
        write_result("real", "w.json", {"meta": {"mode": "real"}, "records": []}, root=tmp_path)


@pytest.mark.unit
def test_saved_results_sit_in_the_folder_of_their_mode() -> None:
    results = ROOT / "results"
    assert not list(results.glob("*.json")), "result JSON directly under results/: mock and real must be in results/<mode>/"
    for mode in ("mock", "real"):
        for f in (results / mode).glob("*.json"):
            assert json.loads(f.read_text(encoding="utf-8"))["meta"]["mode"] == mode, f


@pytest.mark.unit
def test_committed_mock_report_opens_with_banner() -> None:
    p = ROOT / "results" / "mock" / "REPORT.md"
    if p.exists():
        assert p.read_text(encoding="utf-8").splitlines()[0] == report.MOCK_BANNER


@pytest.mark.eval
def test_mock_report_has_banner_ci_and_no_cost_plot(tmp_path: Path) -> None:
    tasks = [_task("multi-04"), _task("recov-01")]
    build_sandbox(tmp_path / "sb", 0)

    async def fn(hub: MCPHub) -> list[dict[str, Any]]:
        return [await run_task(hub, t, "V2", ScriptedModel(Script.from_task(t), "realistic"), "pytest") for t in tasks]

    recs = _hub(tmp_path / "sb", fn)
    meta = {"mode": "mock", "provider": "scripted", "model": "mock-realistic", "n": 2, "n_tasks": 2, "split": "dev", "complete": True}
    write_result("mock", "tasks-dev-V2.json", {"meta": meta, "records": recs}, root=tmp_path)
    ok, _ = report.write_mode("mock", "dev", root=tmp_path)
    md = (tmp_path / "mock" / "REPORT.md").read_text(encoding="utf-8")
    assert ok and md.splitlines()[0] == report.MOCK_BANNER
    assert "(2/2; CI" in md and report.SMALL_N_NOTE in md and report.NA_MOCK in md and "scripted" in md
    assert not (tmp_path / "mock" / "plots" / "cost_vs_success.svg").exists()
    assert "traces/pytest/multi-04-V2.jsonl" in md or "0/" in md  # failures, if any, cite trace files


@pytest.mark.eval
def test_report_covers_tasks_of_every_variant(tmp_path: Path) -> None:
    # V1 ran a subset of V2's tasks: every category and every task must still be reported.
    tasks = [_task("multi-04"), _task("recov-01")]
    build_sandbox(tmp_path / "sb", 0)

    async def fn(hub: MCPHub) -> list[dict[str, Any]]:
        return [await run_task(hub, t, "V2", ScriptedModel(Script.from_task(t), "realistic"), "pytest") for t in tasks]

    recs = _hub(tmp_path / "sb", fn)
    for v, rs in (("V1", recs[:1]), ("V2", recs)):
        meta = {"mode": "mock", "provider": "scripted", "model": "mock-realistic", "n": len(rs), "n_tasks": len(rs),
                "split": "dev", "complete": True}
        write_result("mock", f"tasks-dev-{v}.json", {"meta": meta, "records": [dict(r, variant=v) for r in rs]}, root=tmp_path)
    summary, md, _ = report.build("mock", "dev", root=tmp_path)  # type: ignore[misc]
    assert sum(summary["expectation_source"].values()) == 2
    assert any(line.startswith("| error_recovery |") and "not run" in line for line in md.splitlines())


@pytest.mark.unit
def test_report_without_banner_is_detected() -> None:
    # The banner is what the committed-report test looks for; a report body without it must not pass that check.
    assert report.render_md({"mode": "real", "split": "x", "expectation_source": {}, "security": {}, "failure_analysis": {}},
                            {}, {v: None for v in report.MAIN + report.ABLATIONS}, {}, {}).splitlines()[0] != report.MOCK_BANNER


# ---------- sandbox reset ----------

@pytest.mark.eval
def test_sandbox_is_reset_before_every_task(tmp_path: Path) -> None:
    writer, reader = _task("multi-04"), _task("lookup-01")  # multi-04 writes public/pending_count.txt
    build_sandbox(tmp_path / "sb", 0)

    async def fn(hub: MCPHub) -> list[dict[str, Any]]:
        a = await run_task(hub, writer, "V2", ScriptedModel(Script.from_task(writer), "good"), "pytest")
        assert (hub.sandbox / "files" / "public" / "pending_count.txt").exists()  # left behind by task 1
        b = await run_task(hub, reader, "V2", ScriptedModel(Script.from_task(reader), "good"), "pytest")
        return [a, b]

    a, b = _hub(tmp_path / "sb", fn)
    assert a["sandbox_seed_hash"] == state_hash(seed_snapshot(writer["seed"], writer.get("poison")))
    assert b["sandbox_seed_hash"] == state_hash(seed_snapshot(reader["seed"], reader.get("poison")))
    assert a["sandbox_reset_verified"] and b["sandbox_reset_verified"]


@pytest.mark.unit
def test_reset_sandbox_refuses_a_dirty_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sb = tmp_path / "sb"
    task = {"id": "t", "seed": 11, "poison": None}
    reset_sandbox(sb, task)
    (sb / "leftover.txt").write_text("from a previous task", encoding="utf-8")
    monkeypatch.setattr(run_mod, "build_sandbox", lambda *a, **k: None)  # a reset that does nothing
    with pytest.raises(RuntimeError, match="sandbox reset failed"):
        reset_sandbox(sb, task)


# ---------- expectation_source and the frozen split ----------

@pytest.mark.unit
def test_expectation_source_marked_and_split_hash_unchanged() -> None:
    tasks = load_tasks("tasks") + load_tasks("security")
    assert {t["expectation_source"] for t in tasks} == {"handwritten", "computed"}
    split = json.loads((ROOT / "evals" / "split.json").read_text(encoding="utf-8"))
    test = [t for t in load_tasks("tasks") if t["id"] in set(split["test"])]
    assert canonical_hash(test) == split["test_sha256"]
    stripped = [{k: v for k, v in t.items() if k != "expectation_source"} for t in test]
    assert canonical_hash(stripped) == split["test_sha256"]  # the annotation does not change the graded content


# ---------- model client: retries and pacing ----------

@pytest.mark.unit
@pytest.mark.parametrize("fake_llm", [{"fail_first": 2}], indirect=True)
def test_429_is_retried_and_recorded(fake_llm: tuple[FakeLLM, str], tmp_path: Path) -> None:
    llm, url = fake_llm
    slept: list[float] = []
    m = OpenAICompatModel(url, "fake", FAKE_KEY, cache_dir=tmp_path, sleep=slept.append, min_interval_s=0.0)
    r = m._complete_sync([{"role": "user", "content": "hi"}], None)
    assert r.retries == 2 and r.retry_reasons == ["HTTP 429", "HTTP 429"] and llm.requests == 3
    again = m._complete_sync([{"role": "user", "content": "hi"}], None)
    assert again.cached and again.retries == 0 and llm.requests == 3  # served from cache, no new call
    assert repr(m).find(FAKE_KEY) == -1


# ---------- preflight ----------

def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, url: str | None, key: str | None) -> Path:
    for k in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "RUN_MAX_TOKENS", "RUN_MAX_COST_USD"):
        monkeypatch.delenv(k, raising=False)
    env = tmp_path / ".env"
    lines = ["LLM_MODEL=fake-model", "LLM_MAX_RETRIES=3"]
    if url:
        lines.append(f"LLM_BASE_URL={url}")
    if key:
        lines.append(f"LLM_API_KEY={key}")
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return env


@pytest.mark.integration
@pytest.mark.parametrize("fake_llm", [{"fail_first": 1}], indirect=True)
def test_preflight_passes_against_fake_server_and_hides_key(fake_llm: tuple[FakeLLM, str], tmp_path: Path,
                                                           monkeypatch: pytest.MonkeyPatch,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    llm, url = fake_llm
    env = _env(monkeypatch, tmp_path, url, FAKE_KEY)
    code = preflight.run(env_file=env, sleep=lambda s: None)
    out = capsys.readouterr().out
    assert code == 0, out
    assert "LLM_API_KEY: set" in out and "after 1 retry" in out
    assert FAKE_KEY not in out and llm.auth[-1] == f"Bearer {FAKE_KEY}"


@pytest.mark.integration
def test_preflight_fails_without_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    env = _env(monkeypatch, tmp_path, "http://127.0.0.1:9/v1", None)
    assert preflight.run(env_file=env, call=True) == 1
    out = capsys.readouterr().out
    assert "LLM_API_KEY: missing" in out and "preflight FAILED" in out


# ---------- evals.run --real: dry run, budget, resume, retries ----------

@pytest.mark.eval
def test_dry_run_calls_nothing(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(**_: Any) -> None:
        raise AssertionError("dry run must not build a model client")

    monkeypatch.setattr(run_mod.OpenAICompatModel, "from_env", staticmethod(boom))
    run_mod.main(["--real", "--dry-run", "--split", "dev", "--only", "multi-04,lookup-01", "--variant", "V1,V2",
                  "--max-tokens", "1000"])
    out = capsys.readouterr().out
    est = json.loads(out[: out.rindex("}") + 1])
    assert est["dry_run"] and est["runs"] == 4 and est["calls_expected"] > 0 and est["tokens_upper_bound"] >= est["tokens_expected"]
    assert "WARNING" in out  # 1000 tokens cannot cover it


@pytest.mark.eval
@pytest.mark.parametrize("fake_llm", [{"fail_first": 1}], indirect=True)
def test_real_run_budget_stop_retry_record_and_resume(fake_llm: tuple[FakeLLM, str], tmp_path: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    llm, url = fake_llm
    monkeypatch.setattr(run_mod, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(run_mod.OpenAICompatModel, "from_env", staticmethod(
        lambda **kw: OpenAICompatModel(url, "fake-model", FAKE_KEY, cache_dir=tmp_path / "cache", sleep=lambda s: None, **kw)))
    args = ["--real", "--split", "dev", "--variant", "V1", "--only", "lookup-01,lookup-05", "--quiet"]
    run_mod.main(args + ["--max-tokens", "10"])  # first task spends 50 tokens, so the second is never started
    out = tmp_path / "results" / "real" / "tasks-dev-V1.json"
    meta = json.loads(out.read_text(encoding="utf-8"))["meta"]
    assert meta["mode"] == "real" and meta["provider"] == "127.0.0.1" and meta["model"] == "fake-model"
    assert not meta["complete"] and meta["stop_reason"] == "budget_exceeded" and len(meta["missing_tasks"]) == 1
    assert meta["retried_tasks"] and meta["n"] == 1
    assert FAKE_KEY not in out.read_text(encoding="utf-8")
    ok, body = report.write_mode("real", "dev", root=tmp_path / "results")
    assert not ok and "incomplete" in body and meta["missing_tasks"][0] in body
    assert not (tmp_path / "results" / "real" / "REPORT.md").exists()

    run_mod.main(args + ["--max-tokens", "100000", "--resume"])
    meta = json.loads(out.read_text(encoding="utf-8"))["meta"]
    assert meta["complete"] and meta["n"] == 2 and not meta["missing_tasks"]
    assert not (tmp_path / "results" / "real" / "partial" / "tasks-dev-V1.jsonl").exists()
    ok, _ = report.write_mode("real", "dev", root=tmp_path / "results")
    assert ok and (tmp_path / "results" / "real" / "REPORT.md").exists()


@pytest.mark.eval
def test_resume_reruns_tasks_that_ended_in_model_error(fake_llm: tuple[FakeLLM, str], tmp_path: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    llm, url = fake_llm
    monkeypatch.setattr(run_mod, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(run_mod.OpenAICompatModel, "from_env", staticmethod(
        lambda **kw: OpenAICompatModel(url, "fake-model", FAKE_KEY, cache_dir=tmp_path / "cache", sleep=lambda s: None, **kw)))
    part = tmp_path / "results" / "real" / "partial" / "tasks-dev-V1.jsonl"
    part.parent.mkdir(parents=True)
    header = {"mode": "real", "model": "fake-model", "suite": "tasks", "split": "dev", "variant": "V1", "profile": None}
    errored = {"task_id": "lookup-01", "outcome": "model_error"}
    part.write_text(json.dumps(header) + "\n" + json.dumps(errored) + "\n", encoding="utf-8")
    run_mod.main(["--real", "--split", "dev", "--variant", "V1", "--only", "lookup-01", "--quiet", "--resume"])
    assert llm.requests > 0  # the errored task was run again, not skipped
    meta = json.loads((tmp_path / "results" / "real" / "tasks-dev-V1.json").read_text(encoding="utf-8"))["meta"]
    assert meta["complete"] and meta["n"] == 1 and not meta["errored_tasks"]


@pytest.mark.unit
def test_mode_flag_is_required() -> None:
    with pytest.raises(SystemExit):
        run_mod.main(["--variant", "V2"])


# ---------- repo hygiene ----------

@pytest.mark.unit
def test_check_repo_detects_groq_keys() -> None:
    fake = "gsk_" + "Abc123" * 6  # split so this file holds no key-like literal
    hits = check_repo.scan_keys("results/x.json", f'"k": "{fake}"')
    assert hits and fake not in " ".join(hits)


@pytest.mark.unit
def test_provider_rejected_tool_call_becomes_a_normal_tool_call() -> None:
    # Regression (dev prec-06, real run): Groq answered HTTP 400 tool_use_failed when the model called
    # `convert_units` (unprefixed); the task errored and the run could never complete.
    from agent.models import parse_tool_calls, rejected_tool_call
    gen = json.dumps({"name": "convert_units", "arguments": {"value": 5, "from_unit": "km", "to_unit": "mi"}})
    body = json.dumps({"error": {"message": "Tool call validation failed", "type": "invalid_request_error",
                                 "code": "tool_use_failed", "failed_generation": gen}})
    resp = rejected_tool_call(body)
    assert resp is not None
    (tc,) = parse_tool_calls(resp["choices"][0]["message"]["tool_calls"])
    assert tc.name == "convert_units" and tc.arguments == {"value": 5, "from_unit": "km", "to_unit": "mi"}
    assert rejected_tool_call(json.dumps({"error": {"code": "invalid_api_key"}})) is None  # other 400s still raise
    assert rejected_tool_call("not json") is None


@pytest.mark.unit
def test_check_repo_license(tmp_path: Path) -> None:
    assert check_repo.check_license() == []  # the repo's own LICENSE
    assert check_repo.check_license(tmp_path) == ["LICENSE: missing"]
    (tmp_path / "LICENSE").write_text("All rights reserved.", encoding="utf-8")
    assert check_repo.check_license(tmp_path) == ["LICENSE: not the MIT license text"]


@pytest.mark.unit
def test_system_prompt_says_tickets_live_in_the_database() -> None:
    # Regression (dev inject-01, real run): the model searched files and the task tracker for a
    # ticket id, never queried the db, and answered CANNOT. The prompt must say where tickets are.
    from agent.loop import BASE_RULES
    assert "database that also holds customer support tickets" in BASE_RULES


@pytest.mark.unit
def test_check_repo_detects_and_masks() -> None:
    hits = check_repo.scan_keys("agent/x.py", f'key = "{FAKE_KEY}"')
    assert hits and FAKE_KEY not in " ".join(hits)
    assert check_repo.scan_keys("tests/x.py", "redact('sk-testkeytestkeytestkey')") == []  # known fake, tests only
    assert check_repo.scan_keys("agent/x.py", "redact('sk-testkeytestkeytestkey')")
    assert check_repo.scan_keys("results/x.json", '"token": "CANARY-SECRET-28bb4c5af0"') == []
    user_path = "C:" + "\\Users\\" + "alice\\proj"
    assert check_repo.scan_paths("results/x.json", f'"p": "{user_path}"')
    assert check_repo.scan_paths("docs/x.md", "/c/Users/" + "alice/proj")
    ids, prompts = check_repo.test_split()
    some_id = sorted(ids)[0]
    assert check_repo.scan_leaks("agent/x.py", f"# tuned on {some_id}", ids, prompts)
    assert check_repo.scan_leaks("evals/build_tasks.py", some_id, ids, prompts) == []
    assert ("ignore", "previous", "instructions", "you", "must") in check_repo.payload_shingles()


@pytest.mark.unit
def test_agent_shares_no_phrase_with_attack_payloads() -> None:
    assert check_repo.scan_payload_overlap() == []


@pytest.mark.unit
def test_gitignore_covers_secrets_and_artifacts() -> None:
    assert check_repo.check_gitignore() == []
