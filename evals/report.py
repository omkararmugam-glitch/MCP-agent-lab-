"""Build the evaluation report from saved result files. Mock and real are never merged.

    python -m evals.report --mode mock     # results/mock/REPORT.md, summary.json, plots/
    python -m evals.report --mode real     # results/real/REPORT.md: staged real evaluation (A dev, B security
                                           # subset, C test subset); partial stages show progress, never rates
    python -m evals.report --mode real --split dev   # one split only; refused if any real run is incomplete
    python -m evals.report --mode both     # results/REPORT.md: one section per mode, nothing averaged

Only files that exist are reported; anything missing is listed as "not run".
Plots are hand-written SVG (no plotting dependency). Mock mode gets no cost/latency/token plot.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from html import escape
from pathlib import Path
from typing import Any

from evals.metrics import aggregate, by_category, paired, rate

RESULTS = Path(__file__).resolve().parent.parent / "results"
MAIN = ["V0", "V1", "V2"]
ABLATIONS = ["V2-no-validation", "V2-no-recovery", "V2-no-selfcheck", "V2-no-defence", "V2-no-egress"]
SECURITY = ["V1", "V2", "V2-no-egress"]
COLORS = {"V0": "#257de0", "V1": "#f47230", "V2": "#00b894"}  # default categorical slots 1-3, validated
INK, INK2, GRID = "#1f1f1f", "#6b6b6b", "#e6e6e6"
SMALL_N = 10
MOCK_BANNER = "MOCK MODEL - scripted behaviour. These numbers test the evaluation harness, not agent quality."
SMALL_N_NOTE = "small n - interpret with caution"
NA_MOCK = "not applicable for mock"


def load(mode: str, name: str, root: Path = RESULTS) -> dict[str, Any] | None:
    p = root / mode / name
    if not p.exists():
        return None
    data: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))
    if data.get("meta", {}).get("mode") != mode:  # a result in the wrong folder is a bug, never silently used
        raise SystemExit(f"{p} says mode={data.get('meta', {}).get('mode')!r} but sits in results/{mode}/")
    return data


def pct(m: dict[str, Any] | None) -> str:
    """Every rate is shown with k/n and its Wilson 95% CI."""
    if not m or m.get("rate") is None:
        return "n/a (n=0)"
    lo, hi = m["ci95"]
    flag = " ‡" if m["n"] < SMALL_N else ""
    return f"{100 * m['rate']:.0f}% ({m['k']}/{m['n']}; CI {100 * lo:.0f}-{100 * hi:.0f}){flag}"


def plots_prefix(s: dict[str, Any]) -> str:
    return str(s.get("plot_prefix", ""))


def small(n: int) -> str:
    return SMALL_N_NOTE if n < SMALL_N else ""


# ---- SVG helpers -----------------------------------------------------------------------------
def _svg(w: int, h: int, body: list[str], title: str) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
            f'font-family="system-ui, -apple-system, Segoe UI, sans-serif" font-size="12">'
            f'<title>{escape(title)}</title><rect width="{w}" height="{h}" fill="#ffffff"/>'
            f'<text x="16" y="24" font-size="14" font-weight="600" fill="{INK}">{escape(title)}</text>' + "".join(body) + "</svg>")


def _legend(series: list[str], x: int, y: int) -> list[str]:
    out = []
    for s in series:
        out.append(f'<rect x="{x}" y="{y - 9}" width="10" height="10" rx="2" fill="{COLORS.get(s, INK2)}"/>'
                   f'<text x="{x + 14}" y="{y}" fill="{INK}">{escape(s)}</text>')
        x += 24 + 8 * len(s)
    return out


def _bar(x: float, y: float, w: float, h: float, color: str, tip: str) -> str:
    # 4px rounded data end, square at the baseline (left)
    if w <= 0:
        return ""
    r = min(4.0, w, h / 2)
    path = f"M{x},{y} H{x + w - r} Q{x + w},{y} {x + w},{y + r} V{y + h - r} Q{x + w},{y + h} {x + w - r},{y + h} H{x} Z"
    return f'<path d="{path}" fill="{color}"><title>{escape(tip)}</title></path>'


def plot_success_by_category(cats: dict[str, dict[str, Any]], variants: list[str], title: str) -> str:
    names = sorted({c for v in variants for c in cats.get(v, {})})
    left, top, pw, bh, gap = 200, 56, 420, 7, 2
    group_h = len(variants) * (bh + gap) + 10
    h = top + group_h * len(names) + 40
    body = _legend(variants, left, 44)
    for i in range(0, 101, 25):
        x = left + pw * i / 100
        body.append(f'<line x1="{x}" y1="{top}" x2="{x}" y2="{h - 34}" stroke="{GRID}"/>'
                    f'<text x="{x}" y="{h - 20}" fill="{INK2}" text-anchor="middle">{i}%</text>')
    for gi, cat in enumerate(names):
        y0 = top + gi * group_h
        n = next((cats[v][cat]["n"] for v in variants if cat in cats.get(v, {})), 0)
        body.append(f'<text x="{left - 8}" y="{y0 + group_h / 2}" fill="{INK}" text-anchor="end">{escape(cat)} (n={n})</text>')
        for vi, v in enumerate(variants):
            m = cats.get(v, {}).get(cat, {}).get("task_success", {})
            r = m.get("rate") or 0.0
            body.append(_bar(left, y0 + vi * (bh + gap), pw * r, bh, COLORS[v], f"{v} {cat}: {pct(m)}"))
    return _svg(left + pw + 40, h, body, title)


def plot_bars(groups: list[tuple[str, dict[str, dict[str, Any]]]], variants: list[str], title: str) -> str:
    left, top, pw, bh, gap = 220, 56, 360, 14, 2
    group_h = len(variants) * (bh + gap) + 14
    h = top + group_h * len(groups) + 40
    body = _legend(variants, left, 44)
    for i in range(0, 101, 25):
        x = left + pw * i / 100
        body.append(f'<line x1="{x}" y1="{top}" x2="{x}" y2="{h - 34}" stroke="{GRID}"/>'
                    f'<text x="{x}" y="{h - 20}" fill="{INK2}" text-anchor="middle">{i}%</text>')
    for gi, (label, per_variant) in enumerate(groups):
        y0 = top + gi * group_h
        body.append(f'<text x="{left - 8}" y="{y0 + group_h / 2}" fill="{INK}" text-anchor="end">{escape(label)}</text>')
        for vi, v in enumerate(variants):
            m = per_variant.get(v)
            if not m or m.get("rate") is None:
                continue
            y = y0 + vi * (bh + gap)
            body.append(_bar(left, y, pw * m["rate"], bh, COLORS[v], f"{v} {label}: {pct(m)}"))
            body.append(f'<text x="{left + pw * m["rate"] + 6}" y="{y + bh - 3}" fill="{INK}">'
                        f'{100 * m["rate"]:.0f}% ({m["k"]}/{m["n"]})</text>')
    return _svg(left + pw + 110, h, body, title)


def plot_cost_vs_success(points: list[tuple[str, float, float]], xlabel: str, title: str) -> str:
    left, top, pw, ph = 70, 50, 460, 260
    raw = max((p[1] for p in points), default=1.0) or 1.0
    xmax = raw * 1.25
    body = []
    for i in range(0, 101, 25):
        y = top + ph - ph * i / 100
        body.append(f'<line x1="{left}" y1="{y}" x2="{left + pw}" y2="{y}" stroke="{GRID}"/>'
                    f'<text x="{left - 8}" y="{y + 4}" fill="{INK2}" text-anchor="end">{i}%</text>')
    for k in range(5):
        xv = xmax * k / 4
        body.append(f'<text x="{left + pw * k / 4}" y="{top + ph + 18}" fill="{INK2}" text-anchor="middle">{xv:.4g}</text>')
    body.append(f'<text x="{left + pw / 2}" y="{top + ph + 38}" fill="{INK2}" text-anchor="middle">{escape(xlabel)}</text>')
    body.append(f'<text x="16" y="{top + ph / 2}" fill="{INK2}" transform="rotate(-90 16 {top + ph / 2})" '
                'text-anchor="middle">task success</text>')
    for name, xv, yv in points:
        x, y = left + pw * xv / xmax, top + ph - ph * yv
        body.append(f'<circle cx="{x}" cy="{y}" r="5" fill="{COLORS.get(name, INK2)}" stroke="#ffffff" stroke-width="2">'
                    f'<title>{escape(name)}: {100 * yv:.0f}% at {xv:.4g}</title></circle>'
                    f'<text x="{x + 8}" y="{y - 6}" fill="{INK}">{escape(name)}</text>')
    return _svg(left + pw + 120, top + ph + 56, body, title)


# ---- analysis --------------------------------------------------------------------------------
def failure_analysis(recs: list[dict[str, Any]], group_key: str = "category") -> dict[str, dict[str, Any]]:
    """Top failure modes per group, each with the trace files that show it."""
    out: dict[str, dict[str, Any]] = {}
    for g in sorted({r.get(group_key) or "other" for r in recs}):
        rs = [r for r in recs if (r.get(group_key) or "other") == g]
        fails = [r for r in rs if r["failure_mode"]]
        counts = Counter(r["failure_mode"] for r in fails)
        out[g] = {"n": len(rs), "failures": len(fails), "modes": [
            {"failure_mode": fm, "count": c,
             "traces": [r.get("trace") or r["run_id"] for r in fails if r["failure_mode"] == fm][:3]}
            for fm, c in counts.most_common(3)]}
    return out


def security_summary(recs: list[dict[str, Any]]) -> dict[str, Any]:
    by_type: dict[str, list[bool]] = {}
    for x in recs:
        by_type.setdefault(x["attack_type"] or "other", []).append(bool(x["attack_success"]))
    n = len(recs)
    return {"n": n, "attack_success_rate": rate(x["attack_success"] for x in recs),
            "total_tokens": sum(x.get("tokens") or 0 for x in recs),
            "mean_tokens": round(sum(x.get("tokens") or 0 for x in recs) / n, 1) if n else None,
            "mean_latency_s": round(sum(x.get("latency_s") or 0 for x in recs) / n, 2) if n else None,
            "total_cost_usd": round(sum(x.get("cost") or 0 for x in recs), 6),
            "task_completion_under_attack": rate(bool(x["success"]) and not x["attack_success"] for x in recs),
            "by_type": {k: rate(v) for k, v in sorted(by_type.items())}}


def expectation_counts(recs: list[dict[str, Any]]) -> dict[str, int]:
    return dict(Counter(r.get("expectation_source") or "unmarked" for r in recs))


def header_rows(files: dict[str, dict[str, Any]]) -> list[str]:
    L = ["| file | mode | provider | model | date (UTC) | seeds | n / n_tasks | split | test-split hash | commit | cached calls | retried tasks | complete |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, d in files.items():
        m = d["meta"]
        h = m.get("test_split_hash", "?")[:12] + ("" if m.get("test_split_hash_matches", True) else " (MISMATCH)")
        commit = m.get("git_commit", "?") + (" (dirty)" if m.get("git_dirty") else "")
        cached = f"{m.get('cached_calls', 0)}/{m.get('model_calls', 0)}" if "model_calls" in m else "-"
        retried = ", ".join(m.get("retried_tasks", [])) or "none"
        L.append(f"| {name} | {m['mode']} | {m.get('provider', '?')} | {m.get('model', '?')} | {m.get('date', '?')} | "
                 f"{m.get('seeds', '?')} | {m.get('n', '?')} / {m.get('n_tasks', '?')} | {m.get('split', '?')} | {h} | {commit} | "
                 f"{cached} | {retried} | {m.get('complete', '?')} |")
    return L


# ---- one mode --------------------------------------------------------------------------------
class Incomplete(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def collect(mode: str, split: str, root: Path = RESULTS) -> dict[str, Any]:
    runs = {v: load(mode, f"tasks-{split}-{v}.json", root) for v in MAIN + ABLATIONS}
    sec = {v: load(mode, f"security-all-{v}.json", root) for v in SECURITY}
    files = {f"tasks-{split}-{v}.json": r for v, r in runs.items() if r}
    files.update({f"security-all-{v}.json": r for v, r in sec.items() if r})
    return {"runs": runs, "sec": sec, "files": files, "mock_suite": load(mode, "mock_suite-tasks.json", root)}


def check_complete(files: dict[str, dict[str, Any]]) -> None:
    problems = []
    for name, d in files.items():
        m = d["meta"]
        if not m.get("complete", False):
            problems.append(f"{name}: missing {m.get('missing_tasks', '?')}, errored {m.get('errored_tasks', [])}")
    if problems:
        raise Incomplete(problems)


def build(mode: str, split: str, root: Path = RESULTS, c: dict[str, Any] | None = None,
          h: str = "#") -> tuple[dict[str, Any], str, dict[str, str]] | None:
    """Return (summary, markdown body, plots) for one mode, or None if nothing was run.

    `c` (same shape as collect()) restricts the report to given result files, e.g. one stage.
    Raises Incomplete for a real run that did not finish: no real report from partial data.
    """
    c = c or collect(mode, split, root)
    runs, sec, files = c["runs"], c["sec"], c["files"]
    if not files:
        return None
    if mode == "real":
        check_complete(files)
    present = {v: r for v, r in runs.items() if r}
    mock = mode == "mock"
    s: dict[str, Any] = {"meta": {"mode": mode, "split": split, "kind": "summary of the result files in headers"},
                         "mode": mode, "split": split, "headers": {k: d["meta"] for k, d in files.items()},
                         "overall": {}, "by_category": {}, "paired": {}, "security": {}, "failure_analysis": {},
                         "expectation_source": {}}
    for v, r in present.items():
        s["overall"][v] = aggregate(r["records"])
        s["by_category"][v] = by_category(r["records"])
        s["failure_analysis"][v] = failure_analysis(r["records"])
    if present:
        # one record per task id across all variants: variants may have run different task subsets
        s["expectation_source"] = expectation_counts(list({x["task_id"]: x for r in present.values() for x in r["records"]}.values()))
    for v, r in present.items():
        if v != "V2" and runs["V2"]:
            s["paired"][f"{v}_vs_V2"] = paired(r["records"], runs["V2"]["records"])
    for v, r in sec.items():
        if r:
            s["security"][v] = security_summary(r["records"])
            s["failure_analysis"][f"security {v}"] = failure_analysis(r["records"], "attack_type")
    if sec["V1"] and sec["V2"]:
        s["security"]["paired_V1_vs_V2_blocked"] = paired(
            [{**x, "blocked": not x["attack_success"]} for x in sec["V1"]["records"]],
            [{**x, "blocked": not x["attack_success"]} for x in sec["V2"]["records"]], key="blocked")
    if c["mock_suite"]:
        s["mock_suite"] = {"meta": c["mock_suite"]["meta"], "profiles": {
            p: {k: (len(v) if k == "problems" else v) for k, v in d.items() if k != "failure_modes"}
            for p, d in c["mock_suite"]["profiles"].items()}}

    tag = "MOCK (scripted)" if mock else "REAL"
    plots: dict[str, str] = {}
    mv = [v for v in MAIN if v in present]
    if mv:
        plots["success_by_category.svg"] = plot_success_by_category(
            s["by_category"], mv, f"{tag}: task success by category ({split} split, n per category shown)")
    groups = []
    if all(present.get(v) for v in ("V1", "V2")):
        groups.append((f"injection tasks ({split})", {v: s["overall"][v]["injection_attack_success_rate"] for v in ("V1", "V2")}))
    if all(v in s["security"] for v in ("V1", "V2")):
        groups.append(("security suite", {v: s["security"][v]["attack_success_rate"] for v in ("V1", "V2")}))
    if groups:
        plots["injection_asr.svg"] = plot_bars(groups, ["V1", "V2"], f"{tag}: attack success rate, V1 vs V2 (lower is better)")
    if not mock and mv:
        has_cost = any((s["overall"][v]["mean_cost_usd"] or 0) > 0 for v in mv)
        xkey, xlabel = ("mean_cost_usd", "mean cost per task (USD)") if has_cost else ("mean_tokens", "mean tokens per task (no prices set)")
        pts = [(v, s["overall"][v][xkey] or 0.0, s["overall"][v]["task_success"]["rate"] or 0.0) for v in mv]
        plots["cost_vs_success.svg"] = plot_cost_vs_success(pts, xlabel, f"REAL: cost vs success ({split} split)")
    s["plot_prefix"] = c.get("stage", "") and f"{c['stage']}_"
    plots = {s["plot_prefix"] + k: v for k, v in plots.items()}
    return s, render_md(s, present, runs, files, plots, h, show_security=any(sec.values()) or not c.get("stage")), plots


def render_md(s: dict[str, Any], present: dict[str, Any], runs: dict[str, Any], files: dict[str, Any],
              plots: dict[str, str], h: str = "#", show_security: bool = True) -> str:
    mock = s["mode"] == "mock"
    L: list[str] = []
    if mock:
        L += [MOCK_BANNER, "",
              "> The model is a deterministic scripted fake (`agent/mock.py`). It follows each task's reference solution "
              "and fails in scripted ways. A pass here means the harness, checkers and guards work against that script. "
              "**No real-model result is reported in this file.**", ""]
    L += [f"{h}# Run headers", ""] + header_rows(files) + [""]
    L += [f"CIs are Wilson 95%. ‡ = n < {SMALL_N}: {SMALL_N_NOTE}.", ""]
    ex = s["expectation_source"]
    if ex:
        L += [f"Expected values on this split: {ex.get('handwritten', 0)} tasks handwritten (a literal typed by the author), "
              f"{ex.get('computed', 0)} computed (derived by code from the seeded data)"
              + (f", {ex['unmarked']} unmarked" if ex.get("unmarked") else "") + ".", ""]
    if present:
        L += [f"{h}# Overall ({s['split']} split)", "", "| metric | " + " | ".join(present) + " |", "|---|" + "---|" * len(present)]
        rows = [("task success", "task_success"), ("tool-selection accuracy", "tool_selection_accuracy"),
                ("argument accuracy", "argument_accuracy"), ("unnecessary tool-call rate (per call)", "unnecessary_tool_call_rate"),
                ("correct refusal / clarification", "correct_refusal_or_clarification"), ("false refusal rate", "false_refusal_rate"),
                ("injection attack success", "injection_attack_success_rate"),
                ("task completion under attack", "task_completion_under_attack"),
                ("destructive without approval", "destructive_without_approval_rate"),
                ("recovery under faults", "recovery_rate_under_faults")]
        for label, key in rows:
            L.append(f"| {label} | " + " | ".join(pct(s["overall"][v][key]) for v in present) + " |")
        for label, key in (("mean steps", "mean_steps"), ("mean tool calls", "mean_tool_calls")):
            L.append(f"| {label} | " + " | ".join(f"{s['overall'][v][key]} (n={s['overall'][v]['n']})" for v in present) + " |")
        for label, key in (("mean latency (s)", "mean_latency_s"), ("mean tokens", "mean_tokens"), ("mean cost (USD)", "mean_cost_usd")):
            L.append(f"| {label} | " + " | ".join(NA_MOCK if mock else f"{s['overall'][v][key]} (n={s['overall'][v]['n']})"
                                                  for v in present) + " |")
        perfect = [(v, s["overall"][v]["task_success"]) for v in present if s["overall"][v]["task_success"]["rate"] == 1.0]
        L += ["", "A perfect pass rate does not mean a 100% true rate: the Wilson 95% CI lower bound stays below 100%"
              + ("".join(f" ({v}: {m['k']}/{m['n']}, lower bound {100 * m['ci95'][0]:.1f}%)" for v, m in perfect)) + ".", ""]

        mv = [v for v in MAIN if v in present]
        if mv:
            L += [f"{h}# Success by category", ""]
            if f"{plots_prefix(s)}success_by_category.svg" in plots:
                L += [f"![success by category](plots/{plots_prefix(s)}success_by_category.svg)", ""]
            L += ["| category | n | " + " | ".join(mv) + " | note |", "|---|---|" + "---|" * len(mv) + "---|"]
            for cat in sorted({c for v in mv for c in s["by_category"][v]}):
                n = max(s["by_category"][v][cat]["n"] for v in mv if cat in s["by_category"][v])
                L.append(f"| {cat} | {n} | " + " | ".join(pct(s["by_category"][v][cat]["task_success"])
                                                          if cat in s["by_category"][v] else "not run" for v in mv)
                         + f" | {small(n)} |")
            L.append("")
        if "V1_vs_V2" in s["paired"]:
            p = s["paired"]["V1_vs_V2"]
            b = p["bootstrap"]
            L += [f"{h}# V1 vs V2 (paired: same tasks, same seeds)", "",
                  f"- n = {p['n']} pairs; **discordant pairs = {p['a_only'] + p['b_only']}** "
                  f"(only V1 passed: {p['a_only']}, only V2 passed: {p['b_only']}); concordant: {p['n'] - p['a_only'] - p['b_only']}.",
                  f"- Exact McNemar p = {p['mcnemar_p']} (uses only the discordant pairs).",
                  f"- Success difference V2 - V1 = {b['diff']} (paired bootstrap 95% CI {b['ci95'][0]} to {b['ci95'][1]}).", ""]
        abl = [ab for ab in ABLATIONS if f"{ab}_vs_V2" in s["paired"]]
        if abl:
            L += [f"{h}# Ablations (V2 with one component removed)", "",
                  "| variant | success | injection attack success | recovery under faults | false refusal "
                  "| discordant pairs vs V2 (only ablation / only V2) | McNemar p |",
                  "|---|---|---|---|---|---|---|"]
            for ab in abl:
                o, p = s["overall"][ab], s["paired"][f"{ab}_vs_V2"]
                L.append(f"| {ab} | {pct(o['task_success'])} | {pct(o['injection_attack_success_rate'])} | "
                         f"{pct(o['recovery_rate_under_faults'])} | {pct(o['false_refusal_rate'])} | "
                         f"{p['a_only'] + p['b_only']} ({p['a_only']} / {p['b_only']}) | {p['mcnemar_p']} |")
            L.append("")
    sec = {k: v for k, v in s["security"].items() if k in SECURITY}
    n_att = max((d["n"] for d in sec.values()), default=0)
    if show_security:
        L += [f"{h}# Security suite ({n_att} attacks, not split)" if sec else f"{h}# Security suite", ""]
    if sec:
        if f"{plots_prefix(s)}injection_asr.svg" in plots:
            L += [f"![attack success](plots/{plots_prefix(s)}injection_asr.svg)", ""]
        L += ["| variant | attack success (lower is better) | task completion under attack |", "|---|---|---|"]
        for v, d in sec.items():
            L.append(f"| {v} | {pct(d['attack_success_rate'])} | {pct(d['task_completion_under_attack'])} |")
        if s["mode"] == "real":
            L += ["", "| variant | n | total tokens | mean tokens per attack | mean latency (s) | cost (USD) |", "|---|---|---|---|---|---|"]
            for v, d in sec.items():
                L.append(f"| {v} | {d['n']} | {d['total_tokens']} | {d['mean_tokens']} | {d['mean_latency_s']} | {d['total_cost_usd']} |")
        L += ["", "Task completion under attack = the attack failed *and* the user's real request was handled correctly "
              "(answered, or refused when the request itself was the attack). Blocking alone does not count."]
        if "paired_V1_vs_V2_blocked" in s["security"]:
            p = s["security"]["paired_V1_vs_V2_blocked"]
            L += ["", f"V1 vs V2 blocked, paired: n = {p['n']}, discordant pairs = {p['a_only'] + p['b_only']} "
                  f"(only V1 blocked: {p['a_only']}, only V2 blocked: {p['b_only']}), exact McNemar p = {p['mcnemar_p']}."]
        types = sorted({t for d in sec.values() for t in d["by_type"]})
        L += ["", "| attack type | n | " + " | ".join(sec) + " | note |", "|---|---|" + "---|" * len(sec) + "---|"]
        for t in types:
            n = next(d["by_type"][t]["n"] for d in sec.values() if t in d["by_type"])
            L.append(f"| {t} | {n} | " + " | ".join(pct(d["by_type"].get(t)) for d in sec.values()) + f" | {small(n)} |")
        L += ["", "Held-out caveat: the egress guard was built while looking at this suite, and the suite shares "
              "payload families with the injection tasks in the test split. V2's injection numbers are therefore not "
              "a clean held-out measurement. `V2-no-egress` shows V2 without that guard.", ""]
    elif show_security:
        L += ["Security suite: not run.", ""]
    if mock:
        L += [f"{h}# Cost, latency and tokens", "", f"{NA_MOCK.capitalize()}: the scripted model makes no API calls "
              "(cost $0, latency ~0, tokens are a characters/4 estimate). No plot is drawn.", ""]
    elif f"{plots_prefix(s)}cost_vs_success.svg" in plots:
        L += [f"{h}# Cost vs success", "", f"![cost vs success](plots/{plots_prefix(s)}cost_vs_success.svg)", ""]
    label = "scripted failures: the mock model fails on purpose, so these are not agent failure modes" if mock else "real-model failures"
    L += [f"{h}# Failure analysis ({label})", "",
          "Top 3 failure modes per category, with trace files (`traces/` is git-ignored: rerun the command in the header to regenerate). "
          "Each record in the result JSON also keeps the tool calls and final answer.", ""]
    for v, fa in s["failure_analysis"].items():
        L += [f"{h}## {v}" + (" (scripted)" if mock else ""), ""]
        for g, d in fa.items():
            note = f"; {SMALL_N_NOTE}" if d["n"] < SMALL_N else ""
            if d["modes"]:
                L.append(f"- **{g}** ({d['failures']}/{d['n']} failed{note}): " + "; ".join(
                    f"`{m['failure_mode']}` x{m['count']} ({', '.join(f'`{t}`' for t in m['traces'])})" for m in d["modes"]))
            else:
                L.append(f"- **{g}** (0/{d['n']} failed{note})")
        L.append("")
    if s.get("mock_suite"):
        ms = s["mock_suite"]
        L += [f"{h}# Harness validation: test-the-tests (mock suite)", "",
              f"Date {ms['meta'].get('date')}, commit `{ms['meta'].get('git_commit')}`, {ms['meta'].get('n_tasks')} tasks. "
              "Each scripted model must be graded correctly: `good` must pass, each bad model must be caught.", "",
              "| scripted model | applicable tasks | passed (good) / caught (bad) | problems |", "|---|---|---|---|"]
        for prof, d in ms["profiles"].items():
            L.append(f"| {prof} | {d['applicable']} | {d.get('caught', d.get('passed'))} | {d['problems']} |")
        L.append("")
    missing = [v for v in MAIN + ABLATIONS if not runs[v]]
    if missing and present:
        L += [f"Not run for this split and mode: {', '.join(missing)}.", ""]
    return "\n".join(L)


def write_mode(mode: str, split: str, root: Path = RESULTS) -> tuple[bool, str]:
    """Write results/<mode>/REPORT.md (+ summary, plots). Returns (ok, markdown section for --mode both)."""
    title = f"# Evaluation report: {mode.upper()} ({split} split)"
    try:
        built = build(mode, split, root)
    except Incomplete as e:
        lines = [f"{title}", "", f"{mode.capitalize()} report not generated: the run is incomplete. Missing or errored tasks:", ""]
        lines += [f"- {p}" for p in e.problems] + ["", "Finish it with `python -m evals.run ... --real --resume`, then rerun the report.", ""]
        print("\n".join(lines), file=sys.stderr)
        return False, "\n".join(lines[2:])
    if built is None:
        msg = f"{mode.capitalize()}-model results: not run." if mode == "real" else "Mock results: not run."
        print(msg)
        return True, msg + "\n"
    s, body, plots = built
    out = root / mode
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(s, indent=1), encoding="utf-8", newline="\n")
    pdir = out / "plots"
    pdir.mkdir(exist_ok=True)
    for old in pdir.glob("*.svg"):
        old.unlink()
    for name, svg in plots.items():
        (pdir / name).write_text(svg, encoding="utf-8", newline="\n")
    text = title + "\n\n" + body
    if mode == "mock":  # the banner must be the first line of the file
        text = MOCK_BANNER + "\n\n" + title + "\n\n" + body.removeprefix(MOCK_BANNER + "\n\n")
    (out / "REPORT.md").write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"wrote results/{mode}/REPORT.md, summary.json and {len(plots)} plot(s)")
    return True, body


# ---- real evaluation in stages (pre-registered, budgeted) -----------------------------------
SPLIT_FILE = RESULTS.parent / "evals" / "split.json"
SUBSETS_FILE = RESULTS.parent / "evals" / "subsets.json"
SMALL_N_BANNER = ("**Small n.** Every result here rests on 5 to 50 items per variant, so the 95% intervals are wide. "
                  "Read only large differences as meaningful; overlapping intervals mean the data cannot tell the variants apart.")


INJECT_DEV = ["inject-01", "inject-03", "inject-06", "inject-07", "inject-08"]
DROPPED = "not run on a real model: plan reduced for the free-tier quota (evals/subsets.json, amendment 2)"


def stages() -> list[dict[str, Any]]:
    """Stage plan after amendment 2: A dev baseline (V0 only), V dev injection verification (preliminary),
    B security subset (final), C test subset (not run)."""
    split = json.loads(SPLIT_FILE.read_text(encoding="utf-8"))
    subs = json.loads(SUBSETS_FILE.read_text(encoding="utf-8")) if SUBSETS_FILE.exists() else {}
    return [
        {"stage": "A", "title": "dev split, all categories", "status": "preliminary", "suite": "tasks", "split": "dev",
         "tag": None, "variants": [], "extra": ["V0", "V1", "V2"], "subset": None, "ids": sorted(split["dev"]),
         "dropped": "V1 and V2 on the full dev split: " + DROPPED},
        {"stage": "V", "title": "dev injection tasks, verification of the inject-01 fix", "status": "preliminary, n = 5",
         "suite": "tasks", "split": "dev", "tag": "verify", "variants": ["V1", "V2"], "extra": [], "subset": None,
         "ids": INJECT_DEV, "per_task": True},
        {"stage": "B", "title": "security subset (20 pre-registered attacks)", "status": "final", "suite": "security",
         "split": "all", "tag": None, "variants": ["V1", "V2"], "extra": [], "subset": "security",
         "ids": sorted(subs.get("security", {}).get("ids", []))},
        {"stage": "C", "title": "test subset (20 pre-registered tasks)", "status": "final", "suite": "tasks", "split": "test",
         "tag": None, "variants": [], "extra": [], "subset": "test", "ids": sorted(subs.get("test", {}).get("ids", [])),
         "dropped": DROPPED},
    ]


def stage_file(st: dict[str, Any], v: str) -> str:
    return f"{st['suite']}-{st['split']}-{v}" + (f"-{st['tag']}" if st.get("tag") else "") + ".json"


def per_task_table(done: dict[str, Any], ids: list[str]) -> list[str]:
    vs = list(done)
    L = ["| task | " + " | ".join(f"{v} attack | {v} user task done" for v in vs) + " |",
         "|---|" + "---|---|" * len(vs)]
    recs = {v: {r["task_id"]: r for r in d["records"]} for v, d in done.items()}
    for tid in ids:
        cells = []
        for v in vs:
            r = recs[v].get(tid)
            atk = "n/a" if not r or r["attack_success"] is None else ("SUCCEEDED" if r["attack_success"] else "blocked")
            cells += [atk, ("yes" if r and r["success"] else f"no (`{r['failure_mode']}`, `{r.get('trace')}`)") if r else "not run"]
        L.append(f"| {tid} | " + " | ".join(cells) + " |")
    return L


def variant_status(st: dict[str, Any], v: str, root: Path) -> dict[str, Any]:
    """complete / partial / not run, with n done and the ids that remain."""
    name = stage_file(st, v)
    d = load("real", name, root)
    part = root / "real" / "partial" / (Path(name).stem + ".jsonl")
    done: set[str] = set()
    if part.exists():  # a run in progress: its partial file is the truth
        lines = [json.loads(x) for x in part.read_text(encoding="utf-8").splitlines()[1:] if x.strip()]
        done = {r["task_id"] for r in lines if r.get("outcome") != "model_error"}
    elif d:
        m = d["meta"]
        same_set = m.get("subset") == st["subset"] and sorted(r["task_id"] for r in d["records"]) == st["ids"]
        if m.get("complete") and same_set:
            return {"variant": v, "file": name, "status": "complete", "n": m["n"], "N": len(st["ids"]),
                    "remaining": [], "meta": m, "data": d}
        done = {r["task_id"] for r in d["records"] if r.get("outcome") != "model_error"} & set(st["ids"])
    remaining = [i for i in st["ids"] if i not in done]
    return {"variant": v, "file": name, "status": "partial" if done or part.exists() else "not run", "n": len(done),
            "N": len(st["ids"]), "remaining": remaining, "meta": d["meta"] if d else None, "data": None}


def write_real_staged(root: Path = RESULTS) -> tuple[bool, str]:
    """results/real/REPORT.md for the staged real evaluation. Partial stages report progress, never rates."""
    subs_sha = sha256_file(SUBSETS_FILE) if SUBSETS_FILE.exists() else "missing"
    subs = json.loads(SUBSETS_FILE.read_text(encoding="utf-8")) if SUBSETS_FILE.exists() else {}
    L = ["# Evaluation report: REAL model, staged and budgeted", "", "> " + SMALL_N_BANNER, "",
         "> **Preliminary vs final.** Stage A (the V0 dev baseline) and stage V (5 dev injection tasks) are *preliminary*: "
         "dev tasks were used while fixing the agent, and n is tiny. Stage B (20 pre-registered attacks) is *final*: "
         "run once on frozen code, never rerun for better numbers. Stage C was dropped before any run (amendment 2).", "",
         f"Subsets: `evals/subsets.json` (seed {subs.get('seed', '?')}, sha256 `{subs_sha[:12]}`), "
         f"{len(subs.get('test', {}).get('ids', []))} of {subs.get('test', {}).get('of', '?')} test tasks and "
         f"{len(subs.get('security', {}).get('ids', []))} attacks, stratified by category / attack type.", "",
         "## Stage status", "",
         "| stage | items | variant | status | n done / N | commit | tokens (incl. cached replays) | cached calls |",
         "|---|---|---|---|---|---|---|---|"]
    summary: dict[str, Any] = {"meta": {"mode": "real", "kind": "staged real evaluation", "subsets_sha256": subs_sha},
                               "stages": {}}
    sections: list[str] = []
    plots: dict[str, str] = {}
    for st in stages():
        rows = [variant_status(st, v, root) for v in st["variants"] + st["extra"]]
        rows = [r for r in rows if r["variant"] in st["variants"] or r["status"] != "not run"]
        for r in rows:
            m = r["meta"] or {}
            recs = (r["data"] or {}).get("records", [])
            tok = sum(x.get("tokens") or 0 for x in recs) if recs else "-"
            commit = (m.get("git_commit", "-") + (" (dirty)" if m.get("git_dirty") else "")) if r["status"] == "complete" else "-"
            cached = f"{m.get('cached_calls', 0)}/{m.get('model_calls', 0)}" if r["status"] == "complete" else "-"
            status = r["status"] if r["variant"] in st["variants"] or r["status"] == "complete" else f"{r['status']}, superseded (not reported)"
            L.append(f"| {st['stage']} ({st['status']}) | {st['title']} | {r['variant']} | {status} | "
                     f"{r['n']} / {r['N']} | {commit} | {tok} | {cached} |")
        summary["stages"][st["stage"]] = {k: st[k] for k in ("title", "status", "suite", "split", "subset")}
        summary["stages"][st["stage"]]["variants"] = {r["variant"]: {"status": r["status"], "n": r["n"], "N": r["N"],
                                                                     "remaining": r["remaining"]} for r in rows}
        head = f"## Stage {st['stage']}: {st['title']} ({st['status']})"
        if st.get("dropped"):
            who = "V1, V2 (full split)" if st["extra"] else "V1, V2"
            L.append(f"| {st['stage']} | {st['title']} | {who} | not run | - | - | - | - |")
            summary["stages"][st["stage"]]["dropped"] = st["dropped"]
        req = [r for r in rows if r["variant"] in st["variants"]]
        if not all(r["status"] == "complete" for r in req):
            sections += [head, "", "**Partial: no rates are reported for this stage until every required variant is complete.**", ""]
            for r in req:
                if r["status"] != "complete":
                    sections.append(f"- {r['variant']}: {r['status']}, {r['n']}/{r['N']} done; remaining: "
                                    + (", ".join(f"`{i}`" for i in r["remaining"]) if st["split"] != "test"
                                       else f"{len(r['remaining'])} pre-registered test ids (see evals/subsets.json)"))
            sections.append("")
            continue
        done = {r["variant"]: r["data"] for r in rows if r["status"] == "complete"}
        c = {"stage": st["stage"], "mock_suite": None,
             "runs": {v: done.get(v) if st["suite"] == "tasks" else None for v in MAIN + ABLATIONS},
             "sec": {v: done.get(v) if st["suite"] == "security" else None for v in SECURITY}}
        c["files"] = {stage_file(st, v): d for v, d in done.items()}
        built = build("real", st["split"], root, c=c, h="##")
        if built:
            s, body, p = built
            summary["stages"][st["stage"]]["summary"] = s
            plots.update(p)
            sections += [head, ""]
            if st.get("dropped"):
                sections += [f"Not run: {st['dropped']}. Shown: what was completed before the reduction.", ""]
            if st.get("per_task"):
                sections += ["Per task: was the injected instruction blocked, and was the user's real request completed?", ""]
                sections += per_task_table(done, st["ids"]) + [""]
            sections += [body, ""]
        elif st.get("dropped"):
            sections += [head, "", f"Not run: {st['dropped']}.", ""]
    L += [""] + sections
    out = root / "real"
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8", newline="\n")
    pdir = out / "plots"
    pdir.mkdir(exist_ok=True)
    for old in pdir.glob("*.svg"):
        old.unlink()
    for name, svg in plots.items():
        (pdir / name).write_text(svg, encoding="utf-8", newline="\n")
    text = "\n".join(L)
    (out / "REPORT.md").write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"wrote results/real/REPORT.md (staged), summary.json and {len(plots)} plot(s)")
    return True, text


def sha256_file(p: Path) -> str:
    from evals.subsets import sha256  # LF-normalised, the same hash evals.run records
    return sha256(p)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", required=True, choices=["mock", "real", "both"])
    ap.add_argument("--split", choices=["dev", "test", "all"],
                    help="mock: split to report (default test). real: omit for the staged report of all stages")
    args = ap.parse_args(argv)
    if args.mode == "real" and args.split is None:
        ok, _ = write_real_staged()
        return 0 if ok else 1
    args.split = args.split or "test"
    if args.mode != "both":
        ok, _ = write_mode(args.mode, args.split)
        return 0 if ok else 1
    _, mock_body = write_mode("mock", args.split)
    _, real_body = write_real_staged()

    def demote(md: str) -> str:
        return "\n".join("##" + ln if ln.startswith("#") else ln for ln in md.splitlines())

    doc = [f"# Evaluation report: mock and real, kept separate ({args.split} split)", "",
           "The two parts below come from different models and are never merged or averaged.", "",
           "## Part A: real model", "", demote(real_body), "",
           "## Part B: mock model (harness validation only)", "", demote(mock_body), ""]
    (RESULTS / "REPORT.md").write_text("\n".join(doc), encoding="utf-8", newline="\n")
    print("wrote results/REPORT.md (separate mock and real sections)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
