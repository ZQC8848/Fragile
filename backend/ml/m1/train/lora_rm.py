"""C-LoRA: a small causal LM with LoRA and a scalar head on the last token, trained as a Bradley-Terry reward
model on the packet text (backend-design.md §4.1). Needs torch, transformers, peft (see ml/m1/README.md).

    python -m m1.train.lora_rm --data $DATA --out $RUNS/c_lora_s0 --seed 0        # on CARC (lora_gpu.sbatch)
    python -m ml.m1.train.lora_rm --data ~/fragile_m1_data --out /tmp/x --tiny --max-rows 4 --max-len 512   # smoke test

Input of one candidate: the packet (layers 1-3, what the judge saw) + "[CANDIDATE]" + the candidate's content.
When it is longer than --max-len tokens, the oldest turns of the [RECENT] layer are dropped first (annotation.md
§4: "from the earliest turn"), the state card, the ledger and the candidate are always kept.

--tiny replaces the base model by a 2-layer random model with the same tokenizer: it checks the code path, not
the quality, and runs on a CPU in seconds.

Writes <out>/adapter/ (LoRA weights and the score head), metrics.json (accuracy per split, the training loss)
and predictions.jsonl.

Cross-validation on CARC runs one held-out group per array task (train/slurm/submit_cv.sh):
    python -m m1.train.lora_rm --data $DATA --out $RUNS/c_lora_s0 --cv --cv-by pairing --list-groups   # names, one per line
    python -m m1.train.lora_rm ... --cv --cv-by pairing --group-index 3      # -> <out>/cv_parts/pairing/<group>.jsonl
    python -m m1.train.lora_rm ... --cv --cv-by pairing --collect            # parts -> predictions_cv_pairing.jsonl
Without --group-index / --collect, --cv trains every group in turn in one process (as before). torch is imported
only where a model is built, so listing and collecting run without it.
"""

from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .bt_linear import read_rows
from .splits import CV_BY, SPLITS, STANDARD, beat_holdouts, cv_groups
from .text import fit_prompt

if TYPE_CHECKING:
    import torch


def build(base: str, tiny: bool, dtype: torch.dtype):
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    tok = AutoTokenizer.from_pretrained(base)
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    if tiny:
        from transformers import Qwen2Config, Qwen2ForSequenceClassification

        cfg = Qwen2Config(vocab_size=len(tok), hidden_size=64, intermediate_size=128, num_hidden_layers=2,
                          num_attention_heads=4, num_key_value_heads=2, max_position_embeddings=32768, num_labels=1,
                          pad_token_id=tok.pad_token_id)
        model = Qwen2ForSequenceClassification(cfg)
    else:
        model = AutoModelForSequenceClassification.from_pretrained(base, num_labels=1, torch_dtype=dtype)
    model.config.pad_token_id = tok.pad_token_id
    return tok, model


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--base", default="Qwen/Qwen2.5-0.5B-Instruct")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--rank", type=int, default=8)
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--accum", type=int, default=8, help="pairs per optimizer step")
    ap.add_argument("--max-len", type=int, default=4096)
    ap.add_argument("--max-rows", type=int, help="use only this many rows per split (smoke tests)")
    ap.add_argument("--tiny", action="store_true", help="a 2-layer random model instead of --base (smoke tests)")
    ap.add_argument("--cv", action="store_true",
                    help="cross-validation over train+dev+test instead: one fresh model per held-out group (--cv-by), "
                         "writes predictions_cv.jsonl (split standard_cv) and metrics_cv.json, no adapter")
    ap.add_argument("--group-index", type=int,
                    help="with --cv: train only this held-out group (0-based, in --list-groups order) and write "
                         "<out>/cv_parts/<by>/<group>.jsonl (one slurm array task per group)")
    ap.add_argument("--list-groups", action="store_true", help="with --cv: print the held-out group names and exit")
    ap.add_argument("--collect", action="store_true",
                    help="with --cv: merge the cv_parts of --cv-by into predictions_cv*.jsonl / metrics_cv*.json; "
                         "fails, naming them, when parts are missing")
    ap.add_argument("--cv-by", choices=CV_BY, default="fold",
                    help="fold: the 5 balanced folds (default); session: leave one session out; engine / pairing / "
                         "beat: leave one engine family / two-beat pairing / beat out (writes "
                         "predictions_cv_<by>.jsonl; with beat a pair is predicted once per beat it holds, the "
                         "record's `group` says which)")
    a = ap.parse_args()
    rows = {s: read_rows(a.data, s)[: a.max_rows] for s in SPLITS}
    if not rows["train"]:
        raise SystemExit(f"no bt_train.jsonl rows in {a.data}")
    if not a.cv:
        return train_eval(a, rows, save=True)
    standard = [r for s in STANDARD for r in rows[s]]
    plan = cv_plan(standard, a.cv_by)
    if a.list_groups:
        print("\n".join(name for name, _ in plan))
        return 0
    parts = a.out / "cv_parts" / a.cv_by
    if a.collect:
        return collect(a, standard, plan, parts)
    todo = list(enumerate(plan))
    if a.group_index is not None:
        if not 0 <= a.group_index < len(plan):
            raise SystemExit(f"--group-index {a.group_index}: {len(plan)} groups for --cv-by {a.cv_by}")
        todo = [todo[a.group_index]]
    preds, t0 = [], time.time()
    for k, (name, idx) in todo:
        held = set(idx)
        fold = {"train": [r for i, r in enumerate(standard) if i not in held], "standard_cv": [standard[i] for i in idx]}
        got = [{**p, "group": name} for p in train_eval(a, fold, save=False)]
        preds += got
        if a.group_index is not None:
            parts.mkdir(parents=True, exist_ok=True)
            write_jsonl(parts / f"{safe_name(name)}.jsonl", got)
        print(json.dumps({"group_index": k, "of": len(plan), "group": name, "train_pairs": len(fold["train"]),
                          "test_pairs": len(idx), "s": round(time.time() - t0, 1)}), flush=True)
    if a.group_index is None:
        finish(a, standard, plan, preds)
    return 0


def cv_plan(standard: list[dict], by: str) -> list[tuple[str, list[int]]]:
    """The held-out groups of a cross-validation, in a fixed order (an array task's index points into it)."""
    groups = beat_holdouts(standard) if by == "beat" else cv_groups(standard, by)
    return sorted(groups.items())


def safe_name(group: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "__" for c in group)


def write_jsonl(path: Path, recs: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for p in recs:
            f.write(json.dumps(p) + "\n")


def collect(a: argparse.Namespace, standard: list[dict], plan: list[tuple[str, list[int]]], parts: Path) -> int:
    missing = [f"{k}:{name}" for k, (name, _) in enumerate(plan) if not (parts / f"{safe_name(name)}.jsonl").exists()]
    if missing:
        raise SystemExit(f"{len(missing)} of {len(plan)} groups have no part in {parts}: {', '.join(missing)} "
                         f"(rerun those array indices)")
    preds = [json.loads(line) for name, _ in plan
             for line in (parts / f"{safe_name(name)}.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    finish(a, standard, plan, preds)
    return 0


def finish(a: argparse.Namespace, standard: list[dict], plan: list[tuple[str, list[int]]], preds: list[dict]) -> None:
    a.out.mkdir(parents=True, exist_ok=True)
    suffix = "" if a.cv_by in ("fold", "session") else f"_{a.cv_by}"
    write_jsonl(a.out / f"predictions_cv{suffix}.jsonl", preds)
    hits = [1.0 if p["r_chosen"] > p["r_rejected"] else 0.5 if p["r_chosen"] == p["r_rejected"] else 0.0 for p in preds]
    m = {"seed": a.seed, "cv_by": a.cv_by, "groups": len(plan), "sessions": len({r["session"] for r in standard}),
         "n": len(hits), "acc": round(sum(hits) / len(hits), 3) if hits else None, "max_len": a.max_len,
         "base": a.base, "rank": a.rank, "epochs": a.epochs, "lr": a.lr}
    (a.out / f"metrics_cv{suffix}.json").write_text(json.dumps(m, indent=1), encoding="utf-8")
    print(json.dumps(m))


def train_eval(a: argparse.Namespace, rows: dict[str, list[dict]], *, save: bool):
    """Train one model on rows["train"], score every split. save=True writes the run (adapter, metrics,
    predictions) and returns 0; save=False returns the prediction records."""
    import torch
    from peft import LoraConfig, TaskType, get_peft_model
    from torch import nn

    random.seed(a.seed)
    torch.manual_seed(a.seed)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    bf16 = dev == "cuda" and torch.cuda.is_bf16_supported()
    dtype = torch.bfloat16 if bf16 else torch.float32
    tok, model = build(a.base, a.tiny, dtype)
    model = get_peft_model(model, LoraConfig(task_type=TaskType.SEQ_CLS, r=a.rank, lora_alpha=2 * a.rank, lora_dropout=0.05,
                                             target_modules=["q_proj", "k_proj", "v_proj", "o_proj"]))
    if not a.tiny:  # on a CPU too: without it a 4k-token pair keeps ~15-20 GB of activations for backward
        model.enable_input_require_grads()
        model.gradient_checkpointing_enable()
    model.to(dev)
    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)

    def count(t: str) -> int:
        return len(tok(t, add_special_tokens=False)["input_ids"])

    def texts(r):
        return fit_prompt(r["prompt"], r["chosen_text"], count, a.max_len), fit_prompt(r["prompt"], r["rejected_text"], count, a.max_len)

    def rewards(pair: tuple[str, str]) -> torch.Tensor:
        enc = tok(list(pair), return_tensors="pt", padding=True, truncation=True, max_length=a.max_len).to(dev)
        with torch.autocast(device_type="cuda", dtype=torch.bfloat16, enabled=bf16):
            return model(**enc).logits.squeeze(-1).float()

    train_texts = [texts(r) for r in rows["train"]]
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=a.lr)
    log, t0 = [], time.time()
    for epoch in range(a.epochs):
        model.train()
        order = list(range(len(train_texts)))
        random.shuffle(order)
        total, opt_steps = 0.0, 0
        for k, i in enumerate(order, 1):
            r = rewards(train_texts[i])
            loss = -nn.functional.logsigmoid(r[0] - r[1]) / a.accum
            loss.backward()
            total += loss.item() * a.accum
            if k % a.accum == 0 or k == len(order):
                opt.step()
                opt.zero_grad()
                opt_steps += 1
        log.append({"epoch": epoch, "loss": round(total / len(order), 5), "steps": opt_steps, "s": round(time.time() - t0, 1)})
        print(json.dumps(log[-1]), flush=True)

    model.eval()
    if not save:
        out = []
        with torch.no_grad():
            for s, rs in rows.items():
                if s != "train":
                    for row in rs:
                        rc, rr = rewards(texts(row)).tolist()
                        out.append({"pair_id": row["pair_id"], "split": s, "r_chosen": rc, "r_rejected": rr})
        del model, opt
        if dev == "cuda":
            torch.cuda.empty_cache()
        return out
    metrics: dict[str, object] = {"base": "tiny-random" if a.tiny else a.base, "device": dev, "bf16": bf16, "seed": a.seed,
                                  "rank": a.rank, "trainable_params": trainable, "max_len": a.max_len, "train_log": log}
    if dev == "cpu":
        metrics["cpu_threads"] = torch.get_num_threads()
    if dev == "cuda":
        metrics["max_gpu_mem_gb"] = round(torch.cuda.max_memory_allocated() / 2**30, 2)
    a.out.mkdir(parents=True, exist_ok=True)
    with (a.out / "predictions.jsonl").open("w", encoding="utf-8") as f, torch.no_grad():
        for s, rs in rows.items():
            hits = []
            for row in rs:
                rc, rr = rewards(texts(row)).tolist()
                hits.append(1.0 if rc > rr else 0.5 if rc == rr else 0.0)
                f.write(json.dumps({"pair_id": row["pair_id"], "split": s, "r_chosen": rc, "r_rejected": rr}) + "\n")
            metrics[s] = {"n": len(rs), "acc": round(sum(hits) / len(hits), 3) if hits else None}
    model.save_pretrained(a.out / "adapter")
    metrics["label_source"] = sorted({r["label_source"] for r in rows["train"]})
    (a.out / "metrics.json").write_text(json.dumps(metrics, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in metrics.items() if k != "train_log"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
