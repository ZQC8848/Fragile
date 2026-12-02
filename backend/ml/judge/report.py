"""The judge audit report (Task 5 brief §3, §4): one Markdown + JSON file from the audit's runs.

    uv run python -m ml.judge.report --name pilot-audit --runs audit-pilot --set pilot \
        --rewrites len20 --position pos-dev

Sections, each present only when its data exists:
  provenance    judges, models, prompt versions; a loud warning if any result is from the mock
  stability     the same window judged repeatedly: spread per window
  judge~judge   judge vs judge (deepseek-v4-pro vs deepseek-flash): alpha, Spearman, MAE, weighted kappa
  shortcuts     judge score (and, with human ratings, judge ERROR) against length, punctuation and
                confrontation vocabulary; length correlation within each phase
  rewrites      expanded minus concise, same events (human-approved pairs only)
  humans        ordinal alpha with a session-bootstrap interval, pairwise kappa, the human leave-one-out
                reference, and every judge on the same footing (model_vs_loo) and against the full consensus
  position      the pairwise judge: reversal, first-position wins, ties

Nothing here is a pass mark. The report states the numbers; the decision to scale up labelling is a person's
(ml/judge/label.py asks for this report's JSON).
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ml.annotate.tension_store import ANNOT_DIR, load_set, read_ratings
from ml.eval import agreement as ag
from ml.judge.position import summarize as summarize_position
from ml.judge.score import RUNS_DIR, load_windows

AUDIT_DIR = RUNS_DIR.parent / "audit"
FEATURES = ("words_window", "words_last_turn", "narration_words_last_turn", "exclamations", "questions", "confront_terms")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []


def judge_scores(records: list[dict[str, Any]]) -> dict[str, dict[str, list[float]]]:
    """{judge: {window_id: [score per repeat]}} from ok records."""
    out: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for r in records:
        if r.get("ok"):
            out[r["judge"]][r["window_id"]].append(float(r["tension"]))
    return out


def per_window(scores: dict[str, list[float]]) -> dict[str, float]:
    return {w: float(statistics.median(v)) for w, v in scores.items()}


def stability(scores: dict[str, list[float]]) -> dict[str, Any] | None:
    multi = {w: v for w, v in scores.items() if len(v) >= 2}
    if not multi:
        return None
    sds = [statistics.pstdev(v) for v in multi.values()]
    return {"windows": len(multi), "repeats_median": statistics.median(len(v) for v in multi.values()),
            "mean_sd": sum(sds) / len(sds), "any_change": sum(max(v) != min(v) for v in multi.values()) / len(multi),
            "range_ge_2": sum(max(v) - min(v) >= 2 for v in multi.values()) / len(multi)}


def judge_pair(a: dict[str, float], b: dict[str, float]) -> dict[str, Any] | None:
    common = sorted(set(a) & set(b))
    if len(common) < 3:
        return None
    xa, xb = [a[w] for w in common], [b[w] for w in common]
    units = [[round(x), round(y)] for x, y in zip(xa, xb, strict=True)]
    return {"n": len(common), "alpha_ordinal": ag.krippendorff_alpha(units, "ordinal"),
            "alpha_interval": ag.krippendorff_alpha([[x, y] for x, y in zip(xa, xb, strict=True)], "interval"),
            "spearman": ag.spearman(xa, xb), "mae": ag.mae(xa, xb),
            "weighted_kappa": ag.weighted_kappa([round(x) for x in xa], [round(y) for y in xb]),
            "mean_diff": sum(x - y for x, y in zip(xa, xb, strict=True)) / len(common)}


def shortcuts(pred: dict[str, float], windows: dict[str, dict[str, Any]], gold: dict[str, float] | None = None) -> dict[str, Any]:
    ids = [w for w in pred if w in windows]
    out: dict[str, Any] = {"n": len(ids), "score_vs_feature": {}, "within_phase_words": {}}
    for f in FEATURES:
        out["score_vs_feature"][f] = ag.spearman([pred[w] for w in ids], [windows[w]["features"][f] for w in ids])
    phases: dict[str, list[str]] = defaultdict(list)
    for w in ids:
        phases[str((windows[w].get("hidden") or {}).get("story_phase"))].append(w)
    for ph, ws in sorted(phases.items()):
        if len(ws) >= 5:
            out["within_phase_words"][ph] = {"n": len(ws), "spearman": ag.spearman([pred[w] for w in ws], [windows[w]["features"]["words_window"] for w in ws])}
    declared = [w for w in ids if (windows[w].get("hidden") or {}).get("declared_tension") is not None]
    if len(declared) >= 3:
        out["score_vs_declared"] = ag.spearman([pred[w] for w in declared], [float(windows[w]["hidden"]["declared_tension"]) for w in declared])
    if gold:
        g = [w for w in ids if w in gold]
        if len(g) >= 3:
            out["error_vs_feature"] = {f: ag.spearman([pred[w] - gold[w] for w in g], [windows[w]["features"][f] for w in g]) for f in FEATURES}
    return out


def rewrite_effects(pred: dict[str, float], variants: list[dict[str, Any]], approved: set[str], sessions: dict[str, str]) -> dict[str, Any] | None:
    by_orig: dict[str, dict[str, str]] = defaultdict(dict)
    for v in variants:
        by_orig[v.get("variant_of") or v["id"]][v.get("variant") or "original"] = v["id"]
    pairs = [o for o, d in by_orig.items() if o in approved and {"concise", "expanded"} <= set(d) and d["concise"] in pred and d["expanded"] in pred]
    if not pairs:
        return None
    diff = {o: pred[by_orig[o]["expanded"]] - pred[by_orig[o]["concise"]] for o in pairs}
    ci = ag.cluster_bootstrap(pairs, {o: sessions.get(o, o) for o in pairs}, lambda its: sum(diff[i] for i in its) / len(its), n_boot=2000)
    return {"pairs": len(pairs), "expanded_minus_concise": ci,
            "share_expanded_higher": sum(d > 0 for d in diff.values()) / len(pairs)}


def humans(set_name: str, preds: dict[str, dict[str, float]], annot_dir: Path) -> dict[str, Any] | None:
    ratings = read_ratings(annot_dir, set_name)
    if not ratings:
        return None
    task = load_set(set_name, annot_dir)
    item_to_window = {i["item_id"]: i["window_id"] for i in task["items"]}
    recs = [{"item": item_to_window[r["item_id"]], "session": r["session"], "rater": r["rater"], "score": r["score"]} for r in ratings]
    tab, sess = ag.table(recs), ag.sessions_of(recs)
    phase = {item_to_window[i]: h["phase"] for i, h in task.get("hidden", {}).items()}
    items = list(tab)
    out: dict[str, Any] = {
        "ratings": len(ratings), "raters": sorted({r["rater"] for r in ratings}), "items_rated": len(tab),
        "items_with_3plus": sum(len(v) >= 3 for v in tab.values()),
        "alpha_ordinal": ag.alpha_with_ci(recs, "ordinal"), "alpha_interval": ag.krippendorff_alpha(ag.units_from_table(tab), "interval"),
        "alpha_by_phase": ag.breakdown(items, lambda i: phase.get(i, "?"), lambda its: ag.krippendorff_alpha([list(tab[i].values()) for i in its])),
        "pairwise_kappa": ag.pairwise_kappas(tab), "human_reference": ag.human_reference(tab),
        "insufficient_context_rate": sum(r["insufficient_context"] for r in ratings) / len(ratings),
        "most_disputed": sorted(ag.disagreement(tab).items(), key=lambda kv: -kv[1])[:8],
        "judges": {},
    }
    consensus = {i: ag.consensus(v.values()) for i, v in tab.items() if len(v) >= 2}
    for judge, pred in preds.items():
        cov = [i for i in items if i in pred]
        if not cov:
            continue
        out["judges"][judge] = {
            "vs_loo": ag.model_vs_loo(pred, tab), "vs_consensus": ag.model_vs_consensus(pred, tab),
            "mae_ci": ag.cluster_bootstrap(cov, sess, lambda its, p=pred: ag.mae([p[i] for i in its], [consensus[i] for i in its]) if all(i in consensus for i in its) else float("nan")),
        }
    out["_consensus"] = consensus
    return out


def fmt(x: Any) -> str:
    if x is None:
        return "–"
    if isinstance(x, float):
        return "nan" if x != x else f"{x:.3f}"
    return str(x)


def markdown(rep: dict[str, Any]) -> str:
    L = [f"# Judge audit · {rep['name']}", "", f"Generated {rep['created']} by `ml.judge.report`.", ""]
    if rep["mock"]:
        L += ["> **WARNING: some results come from the offline mock, not a real judge. These numbers mean nothing.**", ""]
    L += ["## Provenance", "", "| judge | provider | model | prompt v | prompt hash | windows |", "|---|---|---|---|---|---|"]
    for j, p in rep["provenance"].items():
        L.append(f"| {j} | {p['provider']} | {p['model']} | {p['prompt_version']} | {p['prompt_hash']} | {p['windows']} |")
    if rep.get("stability"):
        L += ["", "## Stability (same window, repeated)", "", "| judge | windows | repeats | mean SD | any change | range ≥ 2 |", "|---|---|---|---|---|---|"]
        for j, s in rep["stability"].items():
            if s:
                L.append(f"| {j} | {s['windows']} | {s['repeats_median']} | {fmt(s['mean_sd'])} | {fmt(s['any_change'])} | {fmt(s['range_ge_2'])} |")
    if rep.get("judge_pairs"):
        L += ["", "## Judge vs judge", "", "| pair | n | α ordinal | α interval | Spearman | MAE | weighted κ | mean diff |", "|---|---|---|---|---|---|---|---|"]
        for k, s in rep["judge_pairs"].items():
            if s:
                L.append(f"| {k} | {s['n']} | {fmt(s['alpha_ordinal'])} | {fmt(s['alpha_interval'])} | {fmt(s['spearman'])} | {fmt(s['mae'])} | {fmt(s['weighted_kappa'])} | {fmt(s['mean_diff'])} |")
    if rep.get("shortcuts"):
        L += ["", "## Shortcuts (Spearman with surface features)", ""]
        for j, s in rep["shortcuts"].items():
            L.append(f"**{j}** (n={s['n']}): " + ", ".join(f"{f} {fmt(v)}" for f, v in s["score_vs_feature"].items()))
            if s.get("within_phase_words"):
                L.append("  - score vs window words within phase: " + ", ".join(f"{p} {fmt(v['spearman'])} (n={v['n']})" for p, v in s["within_phase_words"].items()))
            if "score_vs_declared" in s:
                L.append(f"  - score vs declared (authored) tension: {fmt(s['score_vs_declared'])}")
            if s.get("error_vs_feature"):
                L.append("  - **error vs human consensus** against features: " + ", ".join(f"{f} {fmt(v)}" for f, v in s["error_vs_feature"].items()))
            L.append("")
    if rep.get("rewrites"):
        L += ["## Rewrites (same events, different length; approved pairs only)", ""]
        for j, s in rep["rewrites"].items():
            if s:
                c = s["expanded_minus_concise"]
                L.append(f"- **{j}**: {s['pairs']} pairs; expanded − concise = {fmt(c['point'])} [{fmt(c['lo'])}, {fmt(c['hi'])}]; expanded scored higher in {fmt(s['share_expanded_higher'])}")
        L.append("")
    h = rep.get("humans")
    if h:
        a = h["alpha_ordinal"]
        L += ["## Humans", "", f"{h['ratings']} ratings from {len(h['raters'])} raters on {h['items_rated']} windows ({h['items_with_3plus']} with ≥3 raters).", "",
              f"- **Ordinal α = {fmt(a['point'])}** [{fmt(a['lo'])}, {fmt(a['hi'])}] (session bootstrap, {a['n_clusters']} sessions); interval α = {fmt(h['alpha_interval'])}",
              "- α by phase: " + ", ".join(f"{p} {fmt(v['value'])} (n={v['n']})" for p, v in h["alpha_by_phase"].items()),
              "- pairwise weighted κ: " + ", ".join(f"{k} {fmt(v)}" for k, v in h["pairwise_kappa"].items()),
              f"- human leave-one-out reference: MAE {fmt(h['human_reference']['mae'])}, Spearman {fmt(h['human_reference']['spearman'])} (n={h['human_reference']['n']})",
              f"- insufficient-context rate: {fmt(h['insufficient_context_rate'])}",
              "", "| judge | vs LOO MAE | vs LOO Spearman | vs consensus MAE | MAE 95% CI | vs consensus Spearman |", "|---|---|---|---|---|---|"]
        for j, s in h["judges"].items():
            L.append(f"| {j} | {fmt(s['vs_loo']['mae'])} | {fmt(s['vs_loo']['spearman'])} | {fmt(s['vs_consensus']['mae'])} | [{fmt(s['mae_ci']['lo'])}, {fmt(s['mae_ci']['hi'])}] | {fmt(s['vs_consensus']['spearman'])} |")
        L += ["", "Most disputed windows (max − min rating): " + ", ".join(f"{w} ({d:g})" for w, d in h["most_disputed"]), ""]
    if rep.get("position"):
        L += ["## Position bias (pairwise judge, A/B and B/A)", "", "| judge | pairs | consistent | reversal | first wins | ties |", "|---|---|---|---|---|---|"]
        for j, s in rep["position"].items():
            L.append(f"| {j} | {s['pairs']} | {fmt(s['consistent'])} | {fmt(s['reversal'])} | {fmt(s['first_wins'])} | {fmt(s['tie_rate'])} |")
        L.append("")
    L += ["## Checks done", ""] + [f"- [{'x' if v else ' '}] {k}" for k, v in rep["checks"].items()]
    return "\n".join(L) + "\n"


def build(args: argparse.Namespace, runs_dir: Path = RUNS_DIR, windows_dir: Path | None = None, annot_dir: Path = ANNOT_DIR) -> dict[str, Any]:
    from ml.data.extract_windows import OUT_DIR

    windows = {w["id"]: w for w in load_windows(sorted((windows_dir or OUT_DIR).glob("windows-*.jsonl")))}
    records = [r for run in args.runs for r in read_jsonl(runs_dir / f"{run}.jsonl")]
    variants: list[dict[str, Any]] = []
    approved: set[str] = set()
    for rw in args.rewrites or []:
        variants += read_jsonl(runs_dir / f"rewrites-{rw}.jsonl")
        review = runs_dir / f"rewrites-{rw}.review.json"
        if review.exists():
            approved |= {k for k, v in json.loads(review.read_text(encoding="utf-8"))["pairs"].items() if v is True}
    for v in variants:
        windows.setdefault(v["id"], v)
    scores = judge_scores(records)
    preds = {j: per_window(s) for j, s in scores.items()}
    originals = {j: {w: v for w, v in p.items() if "~" not in w} for j, p in preds.items()}
    rep: dict[str, Any] = {"name": args.name, "created": datetime.now(UTC).isoformat(timespec="seconds"),
                           "runs": args.runs, "set": args.set, "rewrites": args.rewrites, "position_runs": args.position}
    prov: dict[str, Any] = {}
    for r in records:
        if r.get("ok"):
            p = prov.setdefault(r["judge"], {"provider": r["provider"], "model": r["model"], "prompt_version": r["prompt_version"],
                                             "prompt_hash": r["prompt_hash"], "mock": r["mock"], "ids": set()})
            p["ids"].add(r["window_id"])
    for p in prov.values():
        p["windows"] = len(p.pop("ids"))
    rep["provenance"] = prov
    rep["stability"] = {j: stability(s) for j, s in scores.items()}
    js = sorted(originals)
    rep["judge_pairs"] = {f"{a}~{b}": judge_pair(originals[a], originals[b]) for i, a in enumerate(js) for b in js[i + 1:]}
    h = humans(args.set, originals, annot_dir) if args.set else None
    gold = h.pop("_consensus") if h else None
    rep["humans"] = h
    rep["shortcuts"] = {j: shortcuts(p, windows, gold) for j, p in originals.items()}
    sessions = {w: windows[w]["session"] for w in windows}
    rep["rewrites"] = {j: rewrite_effects(p, variants, approved, sessions) for j, p in preds.items()} if variants else None
    pos = [r for run in args.position or [] for r in read_jsonl(runs_dir / f"position-{run}.jsonl")]
    rep["position"] = summarize_position(pos) if pos else None
    rep["mock"] = any(p["mock"] for p in prov.values()) or any(r.get("mock") for r in pos)
    rep["checks"] = {
        "two judges compared": len(js) >= 2 and any(rep["judge_pairs"].values()),
        "stability (repeats)": any(rep["stability"].values()),
        "length/style correlations": bool(rep["shortcuts"]),
        "rewrite pairs (human-approved)": bool(rep["rewrites"] and any(rep["rewrites"].values())),
        "human ratings (α and judge vs humans)": bool(h),
        "position bias (A/B, B/A)": bool(rep["position"]),
        "all results from real judges (no mock)": not rep["mock"],
    }
    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--name", required=True)
    ap.add_argument("--runs", nargs="*", default=[], help="ml.judge.score runs")
    ap.add_argument("--set", help="task set with human ratings (e.g. pilot)")
    ap.add_argument("--rewrites", nargs="*", help="ml.judge.rewrite runs")
    ap.add_argument("--position", nargs="*", help="ml.judge.position runs")
    args = ap.parse_args(argv)
    rep = build(args)
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    (AUDIT_DIR / f"{args.name}.json").write_text(json.dumps(rep, indent=1, default=str) + "\n", encoding="utf-8")
    (AUDIT_DIR / f"{args.name}.md").write_text(markdown(rep), encoding="utf-8")
    print(f"wrote {AUDIT_DIR / (args.name + '.md')}")
    print(json.dumps(rep["checks"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
