"""Stage 5: pairs + labels -> Bradley-Terry rows that M1 training reads directly.

    uv run python -m ml.m1.dataset                      # labels of the live judge (default)
    uv run python -m ml.m1.dataset --annotator judge:mock   # pipeline tests only

Writes $M1_DATA/bt_<split>.jsonl (train, dev, test, nonstandard_test, ...), labels_merged.jsonl (every pair
with its merged verdict) and dataset_report.json.

Merging a pair's two orders (annotation.md §6): the shown label (a / b) is mapped back to a beat; both orders
naming the same beat make a hard preference; both `tie` -> tie; both `both_bad` -> both_bad; anything else is
`inconsistent` (counted, treated like a tie); a pair with one order only is `pending`. Only hard preferences
become training rows; ties and the rest are reported (the tie rate is reported separately, annotation.md §6).

A row holds the model input (`prompt` = packet layers 1-3, `chosen_text`, `rejected_text`), the C-MLP
features, and metadata for evaluation (`meta`: beat ids, round, session, ...). Beat ids are metadata for the
held-out-beat split (backend-design.md §5.3) and must never be fed to a model.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from typing import Any

from .common import STAGE_FILES, data_dir, dumps, iter_jsonl, write_jsonl


def winner(label: dict[str, Any]) -> str:
    """The beat a label prefers, or tie / both_bad."""
    lab = label["label"]
    if lab == "a":
        return label["shown_order"][0]
    if lab == "b":
        return label["shown_order"][1]
    return lab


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
    for old in out_dir.glob("bt_*.jsonl"):
        old.unlink()  # never leave rows of an earlier annotator behind
    if annotator is None:
        return {"annotator": None, "rows": 0, "note": "no live judge labels yet; run `ml.m1.judge --live`, "
                "or pass --annotator judge:mock to test the pipeline", "annotators_found": annotators}
    by_pair: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for lab in labels:
        if lab["annotator"] == annotator and lab["packet_version"] == packets.get(lab["dp_id"], {}).get("packet_version"):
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
                     "pool": pair["pool"], "engine_era": pair["engine_era"], "player_model": pair["player_model"],
                     "dm_policy": pair["dm_policy"], "phase": pair["phase"], "turn": pair["turn"],
                     "dm_top": pair["dm_top"], "dm_chosen": pair["dm_chosen"]},
        })
    write_jsonl(out_dir / "labels_merged.jsonl", merged_rows)
    written = {}
    for split, rows in sorted(out.items()):
        rows.sort(key=lambda r: r["pair_id"])
        written[split] = write_jsonl(out_dir / f"bt_{split}.jsonl", rows)
    picks = first_pick["a"] + first_pick["b"]
    report = {"annotator": annotator, "rows": sum(written.values()), "by_split": written,
              "verdicts": dict(sorted(verdicts.items())),
              "position_bias_first_shown": round(first_pick["a"] / picks, 3) if picks else None}
    (out_dir / "dataset_report.json").write_text(dumps(report), encoding="utf-8")
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--annotator", help="whose labels to use, e.g. judge:deepseek-v4-pro or judge:mock")
    a = ap.parse_args()
    print(dumps(run(annotator=a.annotator)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
