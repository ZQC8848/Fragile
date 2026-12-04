"""Acceptance check K: a new round joins without disturbing what is there.

A fake round `rtest` is made from two real base20 packs (renamed sessions, its own manifest), the way a packed
round arrives after `git pull`. The pipeline runs before and after it lands in the same data directory.
"""

from __future__ import annotations

import copy
import gzip
import io
import json
import shutil
import tarfile
from pathlib import Path

from ml.m1.common import STAGE_FILES, read_jsonl
from ml.m1.tests.conftest import run_pipeline
from ml.m1.tests.test_pipeline import KNOWN_ROUNDS
from selfplay.manifest import MANIFESTS_DIR
from selfplay.pack import PACKS_DIR, read_pack

SOURCES = ("base20-0019", "base20-0010")  # both have paired decisions


def _write_pack(dest: Path, members: dict[str, object], sid: str) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, obj in members.items():
            data = ("".join(json.dumps(x) + "\n" for x in obj) if name.endswith(".jsonl") else json.dumps(obj)).encode()
            ti = tarfile.TarInfo(f"{sid}/{name}")
            ti.size = len(data)
            tar.addfile(ti, io.BytesIO(data))
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(gzip.compress(buf.getvalue(), mtime=0))


def _make_round(packs: Path, manifests: Path) -> list[str]:
    base = json.loads((MANIFESTS_DIR / "base20" / "manifest.json").read_text(encoding="utf-8"))
    entries = {s["id"]: s for s in base["sessions"]}
    sessions, ids = [], []
    for i, src in enumerate(SOURCES):
        sid = f"rtest-{i:04d}"
        pk = read_pack(next(PACKS_DIR.glob(f"base20/*/{src}.tar.gz")))
        pk["selfplay.json"] = {**pk["selfplay.json"], "session": sid, "round": "rtest"}
        pk["persona.json"] = {**pk["persona.json"], "id": sid, "round": "rtest", "tag": "selfplay-rtest", "split": "train"}
        _write_pack(packs / "rtest" / "shard-01" / f"{sid}.tar.gz", pk, sid)
        sessions.append({**copy.deepcopy(entries[src]), "id": sid, "index": i, "split": "train"})
        ids.append(sid)
    m = {**{k: v for k, v in base.items() if k != "sessions"}, "round": "rtest", "tag": "selfplay-rtest", "n": len(sessions),
         "sessions": sessions}
    (manifests / "rtest").mkdir(parents=True)
    (manifests / "rtest" / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    (manifests / "rtest" / "shard-01.json").write_text(json.dumps({**m, "shard": "shard-01", "shards": 1}), encoding="utf-8")
    return ids


def test_a_new_round_is_appended_and_the_old_data_stays_the_same(tmp_path):
    packs, manifests, out = tmp_path / "packs", tmp_path / "manifests", tmp_path / "m1"
    for r in KNOWN_ROUNDS:  # the rounds the numbers are known for; later rounds would only make this slower
        shutil.copytree(PACKS_DIR / r, packs / r)
        shutil.copytree(MANIFESTS_DIR / r, manifests / r)

    before = run_pipeline(out, packs_dir=packs, manifests_dir=manifests)
    old_pairs = {p["pair_id"]: p for p in read_jsonl(out / STAGE_FILES["pairs"])}
    old_labels = {lab["annotation_id"]: lab for lab in read_jsonl(out / STAGE_FILES["judge"])}
    old_fits = {lab["annotation_id"]: lab for lab in read_jsonl(out / STAGE_FILES["judge_fit"])}
    assert before["pairs"]["pairs"] == 82

    new_ids = _make_round(packs, manifests)
    after = run_pipeline(out, packs_dir=packs, manifests_dir=manifests)
    rounds = {r["round"]: r for r in after["extract"]["rounds"]}
    assert rounds["rtest"]["check_ok"] and rounds["rtest"]["packs"] == 2 and "skipped" not in rounds["rtest"]
    assert after["extract"]["data_version"] != before["extract"]["data_version"]

    pairs = {p["pair_id"]: p for p in read_jsonl(out / STAGE_FILES["pairs"])}
    new = {k: p for k, p in pairs.items() if k not in old_pairs}
    assert new and all(p["session"] in new_ids and p["split"] == "train" and p["engine_era"] == "legacy" for p in new.values())
    for k, p in old_pairs.items():  # every old pair is still there, the same
        assert {f: v for f, v in pairs[k].items() if f != "data_version"} == {f: v for f, v in p.items() if f != "data_version"}

    # the judge asked only for the new pairs and the new single-candidate decisions; the old labels are untouched
    new_singles = [x for x in read_jsonl(out / STAGE_FILES["singles"]) if x["session"] in new_ids]
    assert after["judge"]["pairs"]["asked"] == 2 * len(new)
    assert after["judge"]["singles"]["asked"] == len(new_singles)
    labels = {lab["annotation_id"]: lab for lab in read_jsonl(out / STAGE_FILES["judge"])}
    assert all(labels[k] == v for k, v in old_labels.items())
    fits = {lab["annotation_id"]: lab for lab in read_jsonl(out / STAGE_FILES["judge_fit"])}
    assert all(fits[k] == v for k, v in old_fits.items())

    # new and old rows of the training file have the same shape
    rows = read_jsonl(out / "bt_train.jsonl")
    by_round = {}
    for r in rows:
        by_round.setdefault(r["meta"]["round"], set(r)), by_round[r["meta"]["round"]]
    shapes = {frozenset(s) for s in by_round.values()}
    assert "rtest" in by_round and len(shapes) == 1
