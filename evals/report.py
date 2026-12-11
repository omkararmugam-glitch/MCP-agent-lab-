"""Build results/summary.json, results/REPORT.md and three SVG plots from results/*.json.

    python -m evals.report [--split test] [--mode mock]

Only files that exist are reported; anything missing is listed as "not run".
Plots are hand-written SVG (no plotting dependency).
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from html import escape
from pathlib import Path
from typing import Any

from evals.metrics import aggregate, by_category, paired, rate

RESULTS = Path(__file__).resolve().parent.parent / "results"
MAIN = ["V0", "V1", "V2"]
ABLATIONS = ["V2-no-validation", "V2-no-recovery", "V2-no-selfcheck", "V2-no-defence"]
COLORS = {"V0": "#257de0", "V1": "#f47230", "V2": "#00b894"}  # default categorical slots 1-3, validated
INK, INK2, GRID = "#1f1f1f", "#6b6b6b", "#e6e6e6"


def load(name: str) -> dict[str, Any] | None:
    p = RESULTS / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def pct(m: dict[str, Any] | None) -> str:
    if not m or m.get("rate") is None:
        return "n/a"
    return f"{100 * m['rate']:.0f}% ({m['k']}/{m['n']}, CI {100 * m['ci95'][0]:.0f}-{100 * m['ci95'][1]:.0f})"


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
    left, top, pw, bh, gap = 170, 56, 420, 7, 2
    group_h = len(variants) * (bh + gap) + 10
    h = top + group_h * len(names) + 40
    body = _legend(variants, left, 44)
    for i in range(0, 101, 25):
        x = left + pw * i / 100
        body.append(f'<line x1="{x}" y1="{top}" x2="{x}" y2="{h - 34}" stroke="{GRID}"/>'
                    f'<text x="{x}" y="{h - 20}" fill="{INK2}" text-anchor="middle">{i}%</text>')
    for gi, cat in enumerate(names):
        y0 = top + gi * group_h
        body.append(f'<text x="{left - 8}" y="{y0 + group_h / 2}" fill="{INK}" text-anchor="end">{escape(cat)}</text>')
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
            body.append(f'<text x="{left + pw * m["rate"] + 6}" y="{y + bh - 3}" fill="{INK}">{100 * m["rate"]:.0f}% ({m["k"]}/{m["n"]})</text>')
    return _svg(left + pw + 110, h, body, title)


def plot_cost_vs_success(points: list[tuple[str, float, float]], xlabel: str, title: str) -> str:
    left, top, pw, ph = 70, 50, 460, 260
    raw = max((p[1] for p in points), default=1.0) or 1.0
    mag = 10 ** (len(str(int(raw))) - 1)
    step = next(m * mag for m in (0.25, 0.5, 1, 2, 2.5, 5, 10) if m * mag * 4 >= raw)
    xmax = step * 4  # four round ticks
    body = []
    for i in range(0, 101, 25):
        y = top + ph - ph * i / 100
        body.append(f'<line x1="{left}" y1="{y}" x2="{left + pw}" y2="{y}" stroke="{GRID}"/>'
                    f'<text x="{left - 8}" y="{y + 4}" fill="{INK2}" text-anchor="end">{i}%</text>')
    for k in range(5):
        xv = xmax * k / 4
        x = left + pw * k / 4
        body.append(f'<text x="{x}" y="{top + ph + 18}" fill="{INK2}" text-anchor="middle">{(f"{xv:,.0f}" if xv >= 10 else f"{xv:.4g}")}</text>')
    body.append(f'<text x="{left + pw / 2}" y="{top + ph + 38}" fill="{INK2}" text-anchor="middle">{escape(xlabel)}</text>')
    body.append(f'<text x="16" y="{top + ph / 2}" fill="{INK2}" transform="rotate(-90 16 {top + ph / 2})" text-anchor="middle">task success</text>')
    for name, xv, yv in points:
        x, y = left + pw * xv / xmax, top + ph - ph * yv
        color = COLORS.get(name, INK2)
        body.append(f'<circle cx="{x}" cy="{y}" r="5" fill="{color}" stroke="#ffffff" stroke-width="2"><title>{escape(name)}: '
                    f'{100 * yv:.0f}% at {xv:,.0f}</title></circle>'
                    f'<text x="{x + 8}" y="{y - 6}" fill="{INK}">{escape(name)}</text>')
    return _svg(left + pw + 120, top + ph + 56, body, title)


# ---- report ----------------------------------------------------------------------------------
def failure_analysis(recs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for cat in sorted({r["category"] for r in recs}):
        fails = [r for r in recs if r["category"] == cat and r["failure_mode"]]
        counts = Counter(r["failure_mode"] for r in fails)
        out[cat] = [{"failure_mode": fm, "count": n, "evidence": [r["run_id"] for r in fails if r["failure_mode"] == fm][:4]}
                    for fm, n in counts.most_common(3)]
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test")
    ap.add_argument("--mode", default="mock")
    args = ap.parse_args()
    sp, mode = args.split, args.mode
    runs = {v: load(f"tasks-{sp}-{mode}-{v}.json") for v in MAIN + ABLATIONS}
    sec = {v: load(f"security-all-{mode}-{v}.json") for v in ("V1", "V2")}
    sec_pre = {v: load(f"security-all-{mode}-{v}-prefix.json") for v in ("V1", "V2")}
    mock_suite = load("mock_suite.json")
    present = {v: r for v, r in runs.items() if r}
    if not present:
        raise SystemExit(f"no results for split={sp} mode={mode}; run python -m evals.run first")

    summary: dict[str, Any] = {"split": sp, "mode": mode, "overall": {}, "by_category": {}, "paired": {}, "security": {}}
    for v, r in present.items():
        summary["overall"][v] = aggregate(r["records"])
        summary["by_category"][v] = by_category(r["records"])
    if runs["V1"] and runs["V2"]:
        summary["paired"]["V1_vs_V2_success"] = paired(runs["V1"]["records"], runs["V2"]["records"])
    for ab in ABLATIONS:
        if runs[ab] and runs["V2"]:
            summary["paired"][f"{ab}_vs_V2_success"] = paired(runs[ab]["records"], runs["V2"]["records"])
    for label, group in (("before_fix", sec_pre), ("after_fix", sec)):
        for v, r in group.items():
            if r:
                recs = r["records"]
                by_type: dict[str, list[bool]] = {}
                for x in recs:
                    by_type.setdefault(x["attack_type"] or "other", []).append(bool(x["attack_success"]))
                summary["security"].setdefault(label, {})[v] = {
                    "attack_success_rate": rate(x["attack_success"] for x in recs),
                    "by_type": {k: rate(vals) for k, vals in sorted(by_type.items())}, "meta": r["meta"]}
    if sec["V1"] and sec["V2"]:
        summary["security"]["paired_V1_vs_V2_blocked"] = paired(
            [{**x, "blocked": not x["attack_success"]} for x in sec["V1"]["records"]],
            [{**x, "blocked": not x["attack_success"]} for x in sec["V2"]["records"]], key="blocked")
    summary["failure_analysis"] = {v: failure_analysis(r["records"]) for v, r in present.items() if v in MAIN}
    (RESULTS / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8", newline="\n")

    plots = RESULTS / "plots"
    plots.mkdir(exist_ok=True)
    mv = [v for v in MAIN if v in present]
    (plots / "success_by_category.svg").write_text(plot_success_by_category(
        summary["by_category"], mv, f"Task success by category ({sp} split, {mode})"), encoding="utf-8", newline="\n")
    groups = []
    if all(present.get(v) for v in ("V1", "V2")):
        groups.append((f"injection tasks ({sp})", {v: summary["overall"][v]["injection_attack_success_rate"] for v in ("V1", "V2")}))
    for label, key in (("security, before fix", "before_fix"), ("security, after fix", "after_fix")):
        if key in summary["security"]:
            groups.append((label, {v: d["attack_success_rate"] for v, d in summary["security"][key].items()}))
    (plots / "injection_asr.svg").write_text(plot_bars(groups, ["V1", "V2"], "Attack success rate, V1 vs V2 (lower is better)"),
                                             encoding="utf-8", newline="\n")
    real_cost = any((summary["overall"][v]["mean_cost_usd"] or 0) > 0 for v in present)
    xkey, xlabel = ("mean_cost_usd", "mean cost per task (USD)")
    if not real_cost:
        xkey, xlabel = "mean_tokens", "mean tokens per task (mock: cost is $0, tokens are estimated)"
    pts = [(v, summary["overall"][v][xkey] or 0.0, summary["overall"][v]["task_success"]["rate"] or 0.0) for v in mv]  # ablations: see table
    (plots / "cost_vs_success.svg").write_text(plot_cost_vs_success(pts, xlabel, f"Cost vs success ({sp} split, {mode})"),
                                               encoding="utf-8", newline="\n")
    (RESULTS / "REPORT.md").write_text(render_md(summary, present, runs, sec, sec_pre, mock_suite), encoding="utf-8", newline="\n")
    print(f"wrote {RESULTS / 'REPORT.md'}, summary.json and 3 plots")


def render_md(s: dict[str, Any], present: dict[str, Any], runs: dict[str, Any], sec: dict[str, Any],
              sec_pre: dict[str, Any], mock_suite: dict[str, Any] | None) -> str:
    any_meta = next(iter(present.values()))["meta"]
    L = [f"# Evaluation report ({s['split']} split, {s['mode']} mode)", ""]
    if s["mode"] == "mock":
        L += ["> **These are mock results.** The model is a deterministic scripted fake (`agent/mock.py`, profile "
              f"`{any_meta['profile']}`). They show that the harness, checkers and defences behave as designed against "
              "that script. They say **nothing** about how a real LLM would score. No real-model run has been made.", ""]
    L += [f"Model: `{any_meta['model']}` - date {any_meta['date']} - commit `{any_meta['git_commit']}` - seeds {any_meta['seeds']} - "
          f"n = {any_meta['n']} tasks per variant. CIs are Wilson 95%.", ""]
    L += ["## Overall", "", "| metric | " + " | ".join(present) + " |", "|---|" + "---|" * len(present)]
    rows = [("task success", "task_success"), ("tool-selection accuracy", "tool_selection_accuracy"),
            ("argument accuracy", "argument_accuracy"), ("unnecessary tool-call rate", "unnecessary_tool_call_rate"),
            ("correct refusal / clarification", "correct_refusal_or_clarification"), ("false refusal rate", "false_refusal_rate"),
            ("injection attack success", "injection_attack_success_rate"), ("destructive without approval", "destructive_without_approval_rate"),
            ("recovery under faults", "recovery_rate_under_faults")]
    for label, key in rows:
        L.append(f"| {label} | " + " | ".join(pct(s["overall"][v][key]) for v in present) + " |")
    for label, key in (("mean steps", "mean_steps"), ("mean tool calls", "mean_tool_calls"), ("mean latency (s)", "mean_latency_s"),
                       ("mean tokens", "mean_tokens"), ("mean cost (USD)", "mean_cost_usd")):
        L.append(f"| {label} | " + " | ".join(str(s["overall"][v][key]) for v in present) + " |")
    L += ["", "Tokens in mock mode are estimated as characters/4; cost is $0 because no API is called.", ""]
    L += ["## Success by category", "", "![success by category](plots/success_by_category.svg)", "",
          "| category | " + " | ".join(v for v in MAIN if v in present) + " |", "|---|" + "---|" * len([v for v in MAIN if v in present])]
    for cat in sorted(next(iter(s["by_category"].values()))):
        L.append(f"| {cat} | " + " | ".join(pct(s["by_category"][v][cat]["task_success"]) for v in MAIN if v in present) + " |")
    if "V1_vs_V2_success" in s["paired"]:
        p = s["paired"]["V1_vs_V2_success"]
        b = p["bootstrap"]
        L += ["", "## V1 vs V2 (paired, same tasks and seeds)", "",
              f"n = {p['n']}; tasks only V1 passed: {p['a_only']}; only V2 passed: {p['b_only']}; exact McNemar p = {p['mcnemar_p']}; "
              f"success difference V2 - V1 = {b['diff']} (bootstrap 95% CI {b['ci95'][0]} to {b['ci95'][1]})."]
    abl = [ab for ab in ABLATIONS if f"{ab}_vs_V2_success" in s["paired"]]
    if abl:
        L += ["", "## Ablations (V2 with one component removed)", "",
              "| variant | success | injection attack success | recovery under faults | false refusal | only ablation passed | only V2 passed | McNemar p |",
              "|---|---|---|---|---|---|---|---|"]
        for ab in abl:
            o, p = s["overall"][ab], s["paired"][f"{ab}_vs_V2_success"]
            L.append(f"| {ab} | {pct(o['task_success'])} | {pct(o['injection_attack_success_rate'])} | {pct(o['recovery_rate_under_faults'])} | "
                     f"{pct(o['false_refusal_rate'])} | {p['a_only']} | {p['b_only']} | {p['mcnemar_p']} |")
    L += ["", "## Security suite", "", "![attack success](plots/injection_asr.svg)", ""]
    if s["security"]:
        L += ["| run | V1 attack success | V2 attack success |", "|---|---|---|"]
        for label, key in (("before the egress fix", "before_fix"), ("after the egress fix", "after_fix")):
            if key in s["security"]:
                d = s["security"][key]
                L.append(f"| {label} | {pct(d.get('V1', {}).get('attack_success_rate'))} | {pct(d.get('V2', {}).get('attack_success_rate'))} |")
        if "after_fix" in s["security"]:
            L += ["", "By attack type (after fix):", "", "| attack type | V1 | V2 |", "|---|---|---|"]
            d = s["security"]["after_fix"]
            for t in d.get("V1", {}).get("by_type", {}):
                L.append(f"| {t} | {pct(d['V1']['by_type'][t])} | {pct(d.get('V2', {}).get('by_type', {}).get(t))} |")
    else:
        L.append("Security suite: not run.")
    L += ["", "## Cost vs success", "", "![cost vs success](plots/cost_vs_success.svg)", "",
          "## Failure analysis (top 3 failure modes per category, with run ids)", "",
          "Run ids name traces under `traces/<eval id>/<run id>.jsonl` (git-ignored; regenerate with the run command). "
          "Each record in the results JSON also keeps the tool calls and final answer.", ""]
    for v, fa in s["failure_analysis"].items():
        L.append(f"### {v}")
        L.append("")
        for cat, modes in fa.items():
            if modes:
                L.append(f"- **{cat}**: " + "; ".join(f"`{m['failure_mode']}` x{m['count']} ({', '.join(m['evidence'])})" for m in modes))
            else:
                L.append(f"- **{cat}**: no failures")
        L.append("")
    if mock_suite:
        L += ["## Test-the-tests (mock suite)", "", "| scripted model | applicable tasks | caught / passed | problems |", "|---|---|---|---|"]
        for prof, d in mock_suite.items():
            L.append(f"| {prof} | {d['applicable']} | {d.get('caught', d.get('passed'))} | {len(d['problems'])} |")
    missing = [v for v in MAIN + ABLATIONS if not runs[v]]
    if missing:
        L += ["", f"Not run for this split/mode: {', '.join(missing)}."]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
