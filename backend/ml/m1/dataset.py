"""Stage 5: pairs + labels -> Bradley-Terry rows that M1 training reads directly.

    uv run python -m ml.m1.dataset                      # labels of the live judge (default)
    uv run python -m ml.m1.dataset --annotator judge:mock   # pipeline tests only

Writes $M1_DATA/bt_<split>.jsonl (train, dev, test, nonstandard_test, ...), labels_merged.jsonl (every pair
with its merged verdict) and dataset_report.json.

Merging a pair's two orders (annotation.md §6): the shown label (a / b) is mapped back to a beat; both orders
naming the same beat make a hard preference; both `tie` -> tie; both `both_bad` -> both_bad; anything else is
`inconsistent` (counted, treated like a tie); a pair with one order only is `pending`. Only hard preferences
become training rows; ties and the rest are reported (the tie rate is reported separately, annotation.md §6).

Pair labels count only from the current pair prompt (backend/prompts/judge_v<N>.md, the one judge.py asks);
labels of another version (the r1 trial of a v3 pair prompt) are ignored.

Fit labels (judge_fit_labels.jsonl, judge.py task `fits`): per written candidate, does it fit now or should the
moment be improvised (GENERATE_NEW). A candidate's answers (one per prompt run) are pooled: unanimous -> a row of
bt_gen_<split>.jsonl (fits true / false), split -> `inconsistent`, dropped. Those rows train the generate score
r0(situation) of C-linear (train/bt_linear.py): play a candidate only when r(s, c) > r0(s).

A row holds the model input (`prompt` = packet layers 1-3, `chosen_text`, `rejected_text`), the C-MLP
features, and metadata for evaluation (`meta`: beat ids, round, session, ...). Beat ids are metadata for the
held-out-beat split (backend-design.md §5.3) and must never be fed to a model.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from typing import Any

from engine.llm import load_prompt

from .common import SESSION_FIELDS, STAGE_FILES, data_dir, dumps, iter_jsonl, write_jsonl
from .judge import FIT_PROMPT_VERSION


def winner(label: dict[str, Any]) -> str:
    """The beat a label prefers, or tie / both_bad."""
    lab = label["label"]
    if lab == "a":
        return label["shown_order"][0]
    if lab == "b":
        return label["shown_order"][1]
    return lab


def pool_fits(votes: list[bool]) -> str:
    if not votes:
        return "pending"
    return "fits" if all(votes) else "not_fits" if not any(votes) else "inconsistent"


def merge(labels: list[dict[str, Any]]) -> dict[str, Any]:
    by_order = {lab["order"]: lab for lab in labels}
    if set(by_order) != {"ab", "ba"}:
        return {"verdict": "pending", "winner": None}
    w = {o: winner(lab) for o, lab in by_order.items()}
    if w["ab"] == w["ba"]:
        v = w["ab"]
        return {"verdict": v if v in ("tie", "both_bad") else "preference", "winner": v if v not in ("tie", "both_bad") else None}
    return {"verdict": "inconsistent", "winner": None}


def run(*, annotator: str | None = None, out_dir=None) -> dict[str, Any]:
    out_dir = out_dir or data_dir()
    packets = {p["dp_id"]: p for p in iter_jsonl(out_dir / STAGE_FILES["packets"])}
    pairs = list(iter_jsonl(out_dir / STAGE_FILES["pairs"]))
    labels = list(iter_jsonl(out_dir / STAGE_FILES["judge"]))
    annotators = sorted({lab["annotator"] for lab in labels})
    if annotator is None:
        live = [a for a in annotators if a != "judge:mock"]
        if len(live) > 1:
            raise RuntimeError(f"labels from several judges {live}: pick one with --annotator")
        annotator = live[0] if live else None
    for old in out_dir.glob("bt_*.jsonl"):  # bt_<split> and bt_gen_<split>
        old.unlink()  # never leave rows of an earlier annotator behind
    if annotator is None:
        return {"annotator": None, "rows": 0, "note": "no live judge labels yet; run `ml.m1.judge --live`, "
                "or pass --annotator judge:mock to test the pipeline", "annotators_found": annotators}
    pair_version = load_prompt("judge").version
    by_pair: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for lab in labels:
        if (lab["annotator"] == annotator and lab["prompt_version"] == pair_version
                and lab["packet_version"] == packets.get(lab["dp_id"], {}).get("packet_version")):
            by_pair[lab["pair_id"]].append(lab)

    merged_rows, out = [], defaultdict(list)
    verdicts: Counter[str] = Counter()
    first_pick: Counter[str] = Counter()
    for pair in pairs:
        labs = by_pair.get(pair["pair_id"], [])
        m = merge(labs)
        verdicts[f"{pair['split']}:{m['verdict']}"] += 1
        for lab in labs:
            if lab["label"] in ("a", "b"):
                first_pick[lab["label"]] += 1
        merged_rows.append({"pair_id": pair["pair_id"], "dp_id": pair["dp_id"], "split": pair["split"], "annotator": annotator,
                            **m, "labels": [{k: lab[k] for k in ("order", "label", "confidence", "reasons")} for lab in labs]})
        if m["verdict"] != "preference":
            continue
        pk = packets[pair["dp_id"]]
        win = m["winner"]
        lose = pair["b"] if win == pair["a"] else pair["a"]
        out[pair["split"]].append({
            "pair_id": pair["pair_id"], "session": pair["session"], "split": pair["split"],
            "prompt": pk["text"], "chosen_text": pk["cands"][win], "rejected_text": pk["cands"][lose],
            "chosen_feat": pk["cand_features"][win], "rejected_feat": pk["cand_features"][lose],
            "context_features": pk["context_features"],
            "weight": 1.0, "confidence": [lab["confidence"] for lab in labs], "label_source": annotator,
            "packet_version": pk["packet_version"], "data_version": pk["data_version"],
            "meta": {"chosen_beat": win, "rejected_beat": lose, "dp_id": pair["dp_id"], "round": pair["round"],
                     "pool": pair["pool"], "engine_era": pair["engine_era"], **{k: pair.get(k) for k in SESSION_FIELDS},
                     "phase": pair["phase"], "turn": pair["turn"],
                     "dm_top": pair["dm_top"], "dm_chosen": pair["dm_chosen"]},
        })
    write_jsonl(out_dir / "labels_merged.jsonl", merged_rows)
    written = {}
    for split, rows in sorted(out.items()):
        rows.sort(key=lambda r: r["pair_id"])
        written[split] = write_jsonl(out_dir / f"bt_{split}.jsonl", rows)
    gen = gen_rows(out_dir, packets, annotator)
    gen_written = {}
    for split, rows in sorted(gen["rows"].items()):
        rows.sort(key=lambda r: r["id"])
        gen_written[split] = write_jsonl(out_dir / f"bt_gen_{split}.jsonl", rows)
    picks = first_pick["a"] + first_pick["b"]
    report = {"annotator": annotator, "rows": sum(written.values()), "by_split": written,
              "verdicts": dict(sorted(verdicts.items())),
              "position_bias_first_shown": round(first_pick["a"] / picks, 3) if picks else None,
              "gen_rows": gen_written, "fits_verdicts": gen["verdicts"]}
    (out_dir / "dataset_report.json").write_text(dumps(report), encoding="utf-8")
    return report


def gen_rows(out_dir, packets: dict[str, dict[str, Any]], annotator: str) -> dict[str, Any]:
    """One row per (decision, candidate) whose fit answers agree: the generate score's training data."""
    votes: dict[str, list[bool]] = defaultdict(list)
    conf: dict[str, list[int]] = defaultdict(list)
    items = {it["fit_id"]: it for it in iter_jsonl(out_dir / STAGE_FILES["fit_items"])}
    for lab in iter_jsonl(out_dir / STAGE_FILES["judge_fit"]):
        if (lab["annotator"] == annotator and lab["prompt_version"] == FIT_PROMPT_VERSION and lab["fit_id"] in items
                and lab["packet_version"] == packets.get(lab["dp_id"], {}).get("packet_version")):
            votes[lab["fit_id"]].append(bool(lab["fits"]))
            conf[lab["fit_id"]].append(lab["confidence"])
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    verdicts: Counter[str] = Counter()
    for fit_id, vs in sorted(votes.items()):
        it = items[fit_id]
        dp_id, beat, pk = it["dp_id"], it["beat"], packets[it["dp_id"]]
        source = "single" if it["n_written"] == 1 else "paired"
        v = pool_fits(vs)
        verdicts[f"{it['split']}:{source}:{v}"] += 1
        if v not in ("fits", "not_fits"):
            continue
        out[it["split"]].append({
            "id": f"{dp_id}:{beat}", "session": it["session"], "split": it["split"], "dp_id": dp_id, "beat": beat,
            "fits": v == "fits", "cand_feat": pk["cand_features"][beat], "context_features": pk["context_features"],
            "source": source, "votes": len(vs), "confidence": conf[fit_id], "label_source": annotator,
            "packet_version": pk["packet_version"], "data_version": pk["data_version"],
            "meta": {"dp_id": dp_id, "beat": beat, "round": it["round"], "pool": it["pool"], "phase": it["phase"],
                     "turn": it["turn"], "n_written": it["n_written"], "has_generate_new": it["has_generate_new"],
                     **{k: it.get(k) for k in SESSION_FIELDS}},
        })
    return {"rows": out, "verdicts": dict(sorted(verdicts.items()))}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--annotator", help="whose labels to use, e.g. judge:deepseek-v4-pro or judge:mock")
    a = ap.parse_args()
    print(dumps(run(annotator=a.annotator)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
