"""C-LoRA cross-validation plumbing without torch: list the groups, write per-group parts as array tasks would,
collect them, and report them with eval.lora_report (ml/m1/train/lora_rm.py, train/slurm/submit_cv.sh)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from ml.m1.eval import lora_report
from ml.m1.tests.test_eval_baselines import ROWS
from ml.m1.train import lora_rm


@pytest.fixture()
def data(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    rows = [{**r, "pair_id": f"p{i}", "split": "train", "label_source": "judge:test"} for i, r in enumerate(ROWS)]
    (d / "bt_train.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return d


def _main(monkeypatch: pytest.MonkeyPatch, *args: str) -> int:
    monkeypatch.setattr(sys, "argv", ["lora_rm", *args])
    return lora_rm.main()


@pytest.mark.parametrize("by", ["fold", "pairing", "beat"])
def test_parts_collect_and_report(data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                  capsys: pytest.CaptureFixture[str], by: str) -> None:
    out = tmp_path / "runs" / "c_lora_s0"
    base = ["--data", str(data), "--out", str(out), "--cv", "--cv-by", by]
    _main(monkeypatch, *base, "--list-groups")
    names = capsys.readouterr().out.split()
    standard = lora_rm.read_rows(data, "train")
    plan = lora_rm.cv_plan(standard, by)
    assert names == [n for n, _ in plan]

    def fake_train_eval(a, rows, *, save):  # the judge's beat always gets the higher reward
        return [{"pair_id": r["pair_id"], "split": "standard_cv", "r_chosen": 1.0, "r_rejected": 0.0} for r in rows["standard_cv"]]

    monkeypatch.setattr(lora_rm, "train_eval", fake_train_eval)
    _main(monkeypatch, *base, "--group-index", "0")
    with pytest.raises(SystemExit, match="have no part"):  # the other groups are missing
        _main(monkeypatch, *base, "--collect")
    for k in range(1, len(plan)):
        _main(monkeypatch, *base, "--group-index", str(k))
    _main(monkeypatch, *base, "--collect")
    suffix = "" if by == "fold" else f"_{by}"
    m = json.loads((out / f"metrics_cv{suffix}.json").read_text(encoding="utf-8"))
    assert m["acc"] == 1.0 and m["groups"] == len(plan)
    assert m["n"] == (2 * len(ROWS) if by == "beat" else len(ROWS))

    rep = lora_report(tmp_path / "runs", out_dir=data)
    blk = rep["families"]["c_lora"][by]
    assert blk["acc_mean"] == 1.0 and blk["missing"] == 0
    assert (tmp_path / "runs" / "lora_report.md").exists()
