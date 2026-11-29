"""One pipeline run over the packs in the repository, shared by the tests (mock judge, no network, no cost)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ml.m1 import dataset, extract, judge, packet, pairs
from ml.m1.common import STAGE_FILES, read_jsonl


def run_pipeline(out: Path, **extract_kw) -> dict:
    reports = {"extract": extract.run(out_dir=out, **extract_kw)}
    reports["packet"] = packet.run(out_dir=out)
    reports["pairs"] = pairs.run(out_dir=out)
    reports["judge"] = judge.run(out_dir=out)
    reports["dataset"] = dataset.run(annotator="judge:mock", out_dir=out)
    return reports


@pytest.fixture(scope="session")
def built(tmp_path_factory) -> dict:
    out = tmp_path_factory.mktemp("m1")
    reports = run_pipeline(out)
    return {
        "dir": out,
        "reports": reports,
        "dps": read_jsonl(out / STAGE_FILES["extract"]),
        "packets": read_jsonl(out / STAGE_FILES["packets"]),
        "pairs": read_jsonl(out / STAGE_FILES["pairs"]),
        "labels": read_jsonl(out / STAGE_FILES["judge"]),
    }
