"""Which self-play rounds the pipeline reads, and what each one is for (rounds.yaml).

Rounds are discovered from the packs on disk (backend/data/selfplay/<round>/<shard>/*.tar.gz), so a new round
joins as soon as it is packed and pulled. Each round is first checked with the self-play `check`
(selfplay/pack.py, read-only); a round that fails is skipped unless --allow-unchecked.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from selfplay.manifest import MANIFESTS_DIR, load
from selfplay.pack import PACKS_DIR, check_round

ROUNDS_FILE = Path(__file__).resolve().parent / "rounds.yaml"


@dataclass
class RoundInfo:
    name: str
    packs: list[Path]
    manifest: dict[str, Any] | None
    pool: str  # standard | nonstandard
    use: bool
    split_override: str | None
    check_ok: bool | None
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #: rounds.yaml `assign_split` (seed, ratios, by, folds) for a round whose manifest leaves the split open
    assign_split: dict[str, Any] | None = None
    #: rounds.yaml `content_paths` / `allowed_edits`: which local edits send a session to split `excluded`
    content_paths: tuple[str, ...] = ()
    allowed_edits: tuple[str, ...] = ()

    def public(self) -> dict[str, Any]:
        return {"round": self.name, "packs": len(self.packs), "pool": self.pool, "use": self.use,
                "split_override": self.split_override, "assign_split": self.assign_split, "check_ok": self.check_ok,
                "problems": self.problems[:10], "warnings": self.warnings[:10]}


def load_config(path: Path = ROUNDS_FILE) -> dict[str, Any]:
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {"defaults": cfg.get("defaults") or {}, "rounds": cfg.get("rounds") or {},
            "content_paths": tuple(cfg.get("content_paths") or ()), "allowed_edits": tuple(cfg.get("allowed_edits") or ())}


def discover(packs_dir: Path = PACKS_DIR, manifests_dir: Path = MANIFESTS_DIR, *, config: dict[str, Any] | None = None,
             run_check: bool = True) -> list[RoundInfo]:
    cfg = config or load_config()
    out = []
    for rdir in sorted(p for p in Path(packs_dir).iterdir() if p.is_dir()):
        packs = sorted(rdir.glob("*/*.tar.gz"))
        if not packs:
            continue
        mpath = Path(manifests_dir) / rdir.name / "manifest.json"
        manifest = load(mpath) if mpath.exists() else None
        pool = "nonstandard" if manifest and manifest.get("nonstandard") else "standard"
        rule = {**(cfg["defaults"].get(pool) or {}), **(cfg["rounds"].get(rdir.name) or {})}
        info = RoundInfo(rdir.name, packs, manifest, pool, bool(rule.get("use", True)), rule.get("split_override"), None,
                         assign_split=rule.get("assign_split"), content_paths=cfg.get("content_paths", ()),
                         allowed_edits=cfg.get("allowed_edits", ()))
        if manifest is None:
            info.check_ok = False
            info.problems.append(f"no manifest at {mpath}")
        elif run_check:
            res = check_round(rdir.name, manifests_dir=Path(manifests_dir), packs_dir=Path(packs_dir))
            info.check_ok, info.problems, info.warnings = res["ok"], res["problems"], res["warnings"]
        out.append(info)
    return out
