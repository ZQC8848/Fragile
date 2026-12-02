"""Teacher labels for M4 training, behind the audit gate (Task 5 brief §3: "use a small human-labelled
development set before generating the full training corpus"; annotation.md §12 step 4).

    uv run python -m ml.judge.label --run teacher-v1 --judge judge --audit data/m4/audit/pilot-audit.json --live

The gate: the audit report JSON must show human ratings, two judges compared, and no mock results. A person
can override it with --override-gate "<reason>"; the reason is stored with the labels. Test sessions are
always refused. Labels go to data/m4/labels/<run>.jsonl with a <run>.meta.json beside them; re-running the
same --run resumes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from engine.paths import DATA_DIR
from ml.data import splits as splits_mod
from ml.data.extract_windows import OUT_DIR as WINDOWS_DIR
from ml.judge.score import load_windows, run_scoring

LABELS_DIR = DATA_DIR / "m4" / "labels"
GATE = ("human ratings (α and judge vs humans)", "two judges compared", "all results from real judges (no mock)")


def gate_problems(audit_path: Path | None) -> list[str]:
    if audit_path is None:
        return ["no --audit report given"]
    if not audit_path.exists():
        return [f"{audit_path} does not exist"]
    checks = json.loads(audit_path.read_text(encoding="utf-8")).get("checks", {})
    return [f"audit check not done: {c}" for c in GATE if not checks.get(c)]


def labelled_sessions(labels_dir: Path = LABELS_DIR) -> set[str]:
    out = set()
    for p in labels_dir.glob("*.jsonl"):
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.add(json.loads(line)["session"])
    return out


def main(argv: list[str] | None = None, labels_dir: Path = LABELS_DIR, windows_dir: Path = WINDOWS_DIR) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--run", required=True)
    ap.add_argument("--judge", default="judge", help="endpoint spec of the teacher (default: the judge role, deepseek-v4-pro)")
    ap.add_argument("--split", nargs="+", default=["train"], help="train and/or dev; never test")
    ap.add_argument("--rounds", nargs="*")
    ap.add_argument("--audit", type=Path, help="the audit report JSON (ml.judge.report)")
    ap.add_argument("--override-gate", metavar="REASON", help="label without a complete audit; the reason is recorded")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if "test" in args.split:
        print("teacher labels are never made for test sessions", file=sys.stderr)
        return 1
    problems = gate_problems(args.audit)
    if problems and not args.override_gate:
        print("labelling is gated on the judge audit:\n  " + "\n  ".join(problems) + "\n(or pass --override-gate \"<reason>\")", file=sys.stderr)
        return 1
    frozen = splits_mod.load()
    rows = [w for w in load_windows(sorted(windows_dir.glob("windows-*.jsonl")))
            if (frozen["sessions"].get(w["session"]) or {}).get("split") in args.split
            and (not args.rounds or w.get("round") in args.rounds)]
    splits_mod.assert_not_test([w["session"] for w in rows], frozen, purpose="teacher labels")
    print(json.dumps({"windows": len(rows), "sessions": len({w["session"] for w in rows}), "judge": args.judge,
                      "live": args.live, "gate": "passed" if not problems else f"overridden: {args.override_gate}"}, indent=1))
    if args.dry_run or not rows:
        return 0
    labels_dir.mkdir(parents=True, exist_ok=True)
    meta = {"run": args.run, "judge": args.judge, "split": args.split, "rounds": args.rounds, "live": args.live,
            "audit": str(args.audit) if args.audit else None, "gate_problems": problems, "override_reason": args.override_gate,
            "started": datetime.now(UTC).isoformat(timespec="seconds"), "windows": len(rows)}
    stats = asyncio.run(run_scoring(rows, [args.judge], 1, args.temperature, args.live, labels_dir / f"{args.run}.jsonl",
                                    args.run, args.concurrency, frozen))
    meta.update({"finished": datetime.now(UTC).isoformat(timespec="seconds"), **{k: stats[k] for k in ("ok", "failed", "prompt_version")}})
    (labels_dir / f"{args.run}.meta.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(stats, indent=1))
    return 0 if stats["failed"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
