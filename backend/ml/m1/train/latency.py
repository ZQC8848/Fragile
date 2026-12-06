"""RQ2: how long C-LoRA takes to score one decision, loaded the way an engine would (base model + saved adapter).

    python -m ml.m1.train.latency --data ~/fragile_m1_data --run $RUNS/c_lora_final_s0 --device cuda
    python -m ml.m1.train.latency --data ~/fragile_m1_data --run $RUNS/c_lora_final_s0 --device cpu --n 20

One decision = the two candidates of a BT row scored in one batch (the r1 pair decisions have 2-3 written
candidates), from the text to the two rewards: prompt fitting, tokenization, forward pass. Rows are a fixed sample
of bt_test. The rewards are checked against the run's predictions.jsonl, so a saved adapter that does not load
back (score head missing, wrong base) shows up here. Writes <run>/latency_<device>.json.
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import time
from pathlib import Path

from .bt_linear import read_rows
from .text import fit_prompt


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--run", type=Path, required=True, help="a lora_rm run folder with adapter/ and predictions.jsonl")
    ap.add_argument("--base", default="Qwen/Qwen2.5-0.5B-Instruct")
    ap.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    ap.add_argument("--n", type=int, default=50, help="decisions to time")
    ap.add_argument("--max-len", type=int, default=4096)
    ap.add_argument("--threads", type=int, help="torch CPU threads (default: torch's choice)")
    a = ap.parse_args()

    import torch
    from peft import PeftModel

    from .lora_rm import build

    if a.threads:
        torch.set_num_threads(a.threads)
    bf16 = a.device == "cuda" and torch.cuda.is_bf16_supported()
    dtype = torch.bfloat16 if bf16 else torch.float32
    t_load = time.perf_counter()
    tok, base = build(a.base, False, dtype)
    model = PeftModel.from_pretrained(base, a.run / "adapter").to(a.device).eval()
    load_s = time.perf_counter() - t_load

    rows = read_rows(a.data, "test")
    rows = random.Random(0).sample(rows, min(a.n, len(rows)))
    logged = {}
    for line in (a.run / "predictions.jsonl").read_text(encoding="utf-8").splitlines():
        p = json.loads(line)
        logged[(p["split"], p["pair_id"])] = (p["r_chosen"], p["r_rejected"])

    def count(t: str) -> int:
        return len(tok(t, add_special_tokens=False)["input_ids"])

    def score(r: dict) -> tuple[list[float], int]:
        pair = [fit_prompt(r["prompt"], r["chosen_text"], count, a.max_len),
                fit_prompt(r["prompt"], r["rejected_text"], count, a.max_len)]
        enc = tok(pair, return_tensors="pt", padding=True, truncation=True, max_length=a.max_len).to(a.device)
        with torch.no_grad(), torch.autocast(device_type="cuda", dtype=torch.bfloat16, enabled=bf16):
            out = model(**enc).logits.squeeze(-1).float().tolist()
        if a.device == "cuda":
            torch.cuda.synchronize()
        return out, int(enc["attention_mask"].sum())

    for r in rows[:3]:  # warm-up: kernels, allocator
        score(r)
    ms, toks, dev = [], [], []
    for r in rows:
        t0 = time.perf_counter()
        (rc, rr), n_tok = score(r)
        ms.append((time.perf_counter() - t0) * 1000)
        toks.append(n_tok)
        ref = logged.get(("test", r["pair_id"]))
        if ref:
            dev.append(max(abs(rc - ref[0]), abs(rr - ref[1])))
    res = {"run": str(a.run), "device": a.device, "dtype": str(dtype).replace("torch.", ""),
           "gpu": torch.cuda.get_device_name(0) if a.device == "cuda" else None,
           "cpu_threads": torch.get_num_threads() if a.device == "cpu" else None,
           "decisions": len(ms), "candidates_per_decision": 2, "load_s": round(load_s, 1),
           "ms_per_decision": {"median": round(statistics.median(ms)), "p90": round(pct(ms, 0.9)), "max": round(max(ms))},
           "tokens_per_decision": {"median": statistics.median(toks), "max": max(toks)},
           "max_reward_diff_vs_training_run": round(max(dev), 4) if dev else None}
    if a.device == "cuda":
        res["max_gpu_mem_gb"] = round(torch.cuda.max_memory_allocated() / 2**30, 2)
    (a.run / f"latency_{a.device}.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
